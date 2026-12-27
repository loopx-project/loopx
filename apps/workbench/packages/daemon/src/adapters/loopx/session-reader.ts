import { createHash, randomUUID } from 'node:crypto';
import { constants } from 'node:fs';
import { mkdir, open, readFile, realpath, rename, rm, stat, writeFile, type FileHandle } from 'node:fs/promises';
import { basename, dirname, join } from 'node:path';
import type { PausedGoal } from '../types.js';
import { extractAgyUserText } from '../agy-history.js';
import { maskSecrets } from '../../mask-secrets.js';

/** A local reader, independent of the Workbench event store. Historical text is data, never authority. */
export interface SessionOrigin {
  goalId: string;
  goalInstanceId: string | null;
  agentId: string;
  host: 'agy' | 'codex-app' | 'pi';
  pi?: PausedGoal;
  sessionId: string;
}

type ReadOrigin = Omit<SessionOrigin, 'host'> & { host: SessionOrigin['host'] | 'managed' };

export interface NativeSource extends ReadOrigin {
  path: string;
  fileId: string;
  bytes: number;
  revision: string;
  updatedAt: string;
}

interface Entry {
  start: number;
  length: number;
  digest: string;
  role: 'user' | 'agent';
  turn: number;
  at: string | null;
}

export interface SessionIndex {
  schema: 'loopx_native_session_index_v1';
  source: NativeSource;
  receiver: string | null;
  entries: Entry[];
}

export type SessionQuery =
  | { operation: 'locate' }
  | { operation: 'timeline'; before?: number }
  | { operation: 'search'; text: string; before?: number }
  | { operation: 'read_slice'; event: number; offset?: number };

const digest = (value: string | Buffer) => createHash('sha256').update(value).digest('hex');
const MAX_LINE = 32 * 1024 * 1024;

export async function nativeSource(origin: ReadOrigin, path: string): Promise<NativeSource> {
  const st = await stat(path, { bigint: true });
  if (!st.isFile() || !st.size || st.size > BigInt(Number.MAX_SAFE_INTEGER)) throw new Error('Original session unavailable');
  const fileId = `${st.dev}:${st.ino}`;
  const revision = digest(JSON.stringify([origin.goalId, origin.goalInstanceId, origin.agentId, origin.host,
    origin.sessionId, ...(origin.pi ? [origin.pi.sessionKey, origin.pi.generation] : []), path, fileId, String(st.size), String(st.mtimeNs), String(st.ctimeNs)]));
  return { ...origin, path, fileId, bytes: Number(st.size), revision, updatedAt: st.mtime.toISOString() };
}

function message(source: NativeSource, row: any, seen?: Map<string, string>): { role: Entry['role']; text: string } | null {
  if (source.host === 'managed') {
    if (row?.schema_version !== 'loopx_chat_message_v1') throw new Error('Invalid conversation record');
    return (row.role === 'user' || row.role === 'agent') && typeof row.text === 'string'
      ? { role: row.role, text: row.text } : null;
  }
  if (source.host === 'pi' && row?.type === 'message') {
    const msg = row.message;
    const user = msg?.role === 'user';
    if (!user && !(msg?.role === 'assistant' && msg.stopReason === 'stop')) return null;
    const text = typeof msg.content === 'string' ? msg.content : Array.isArray(msg.content)
      ? msg.content.map((b: any) => b?.type === 'text' && typeof b.text === 'string' ? b.text : '').join('') : '';
    return { role: user ? 'user' : 'agent', text };
  }
  if (source.host === 'agy') {
    if (typeof row?.content !== 'string') return null;
    if (row.type === 'USER_INPUT' || row.source === 'USER_EXPLICIT' || row.source === 'USER') {
      return { role: 'user', text: extractAgyUserText(row.content) };
    }
    if (row.type === 'PLANNER_RESPONSE') return { role: 'agent', text: row.content };
  }
  if (source.host === 'codex-app' && row?.type === 'event_msg') {
    const event = row.payload;
    if (typeof event?.message === 'string') {
      if (event.type === 'user_message') return { role: 'user', text: event.message };
      if (event.type === 'agent_message') return { role: 'agent', text: event.message };
    }
    // Desktop also journals visible messages as completed items. Never replay
    // response_item copies, which can include internal instructions and tool data.
    if (event?.type !== 'item_completed') return null;
    const item = event.item;
    const user = item?.type === 'UserMessage';
    if (!user && item?.type !== 'AgentMessage') return null;
    if (event.thread_id !== source.sessionId) throw new Error('Wrong session');
    if (!Array.isArray(item.content)) return null;
    const textType = user ? 'text' : 'Text';
    const text = item.content.map((part: any) => {
      if (part?.type !== textType) return '';
      if (typeof part.text !== 'string') throw new Error('Invalid conversation record');
      return part.text;
    }).join('');
    // A retry can replay a completed item. Only coalesce a stable identity,
    // never repeated prose. Keep the fingerprint local to this single scan.
    if (seen && typeof event.turn_id === 'string' && event.turn_id && typeof item.id === 'string' && item.id) {
      const key = JSON.stringify([event.turn_id, item.id]);
      const fingerprint = digest(JSON.stringify([item.type, text]));
      const previous = seen.get(key);
      if (previous === fingerprint) return null;
      if (previous) throw new Error('Invalid conversation record');
      seen.set(key, fingerprint);
    }
    return text.trim() ? { role: user ? 'user' : 'agent', text } : null;
  }
  return null;
}

async function openSource(source: NativeSource): Promise<FileHandle> {
  const file = await open(source.path, constants.O_RDONLY | constants.O_NOFOLLOW | constants.O_NONBLOCK);
  try {
    const st = await file.stat({ bigint: true });
    if (!st.isFile() || `${st.dev}:${st.ino}` !== source.fileId || st.size < source.bytes) throw new Error('Original session changed');
    return file;
  } catch (error) {
    await file.close();
    throw error;
  }
}

/** Pi appends branches in the same file. Only the current leaf's ancestry belongs in the handoff. */
class PiBranch {
  private nodes = new Map<string, { parent: string | null; entry?: Entry }>();
  private leaf: string | null = null;

  add(row: any, entry?: Entry) {
    if (!row || row.type === 'session' || typeof row.id !== 'string' || !row.id || this.nodes.has(row.id)
      || row.parentId !== null && !this.nodes.has(row.parentId)) throw new Error('Incomplete Pi branch');
    this.nodes.set(row.id, { parent: row.parentId, entry });
    this.leaf = row.id;
  }

  current(): Entry[] {
    const entries: Entry[] = [];
    let id = this.leaf;
    while (id !== null) {
      const node = this.nodes.get(id)!;
      if (node.entry) entries.push(node.entry);
      id = node.parent;
    }
    let turn = 0;
    for (const entry of entries.reverse()) entry.turn = entry.role === 'user' ? ++turn : turn;
    return entries;
  }
}

/** Index only offsets, roles and digests. No messages, tool arguments, reasoning or attachments on disk. */
async function indexMessages(source: NativeSource): Promise<Entry[]> {
  const entries: Entry[] = [];
  const seen = source.host === 'codex-app' ? new Map<string, string>() : undefined;
  const pi = source.host === 'pi' ? new PiBranch() : null;
  const file = await openSource(source);
  try {
    let tail: Buffer = Buffer.alloc(0);
    let pos = 0;
    let turn = 0;
    const stream = file.createReadStream({ end: source.bytes - 1, autoClose: false, highWaterMark: 512 * 1024 });
    for await (const chunk of stream) {
      const buffer: Buffer = tail.length ? Buffer.concat([tail, chunk]) : chunk;
      let start = 0;
      for (let end; (end = buffer.indexOf(10, start)) >= 0; start = end + 1) {
        const line = buffer.subarray(start, end);
        if (line.length > MAX_LINE) throw new Error('Oversized record');
        const row = JSON.parse(line.toString('utf8'));
        if (source.host === 'codex-app' && (pos === 0 || row?.type === 'session_meta') &&
            (row?.type !== 'session_meta' || row.payload?.id !== source.sessionId)) throw new Error('Wrong session');
        if (pi && pos === 0 && (row?.type !== 'session' || row.id !== source.sessionId)) throw new Error('Wrong session');
        const entry = message(source, row, seen);
        if (entry?.role === 'user') turn++;
        let offset: Entry | undefined;
        if (entry?.text.trim()) {
          const date = row.created_at ?? row.timestamp;
          const at = typeof date === 'string' && Number.isFinite(Date.parse(date)) ? new Date(date).toISOString() : null;
          offset = { start: pos, length: line.length, digest: digest(line), role: entry.role, turn, at };
        }
        if (pi && pos > 0) pi.add(row, offset);
        else if (offset) entries.push(offset);
        pos += line.length + 1;
      }
      tail = buffer.subarray(start);
      if (tail.length > MAX_LINE) throw new Error('Oversized record');
    }
    if (pos !== source.bytes || (await nativeSource(source, source.path)).revision !== source.revision) {
      throw new Error('Session is being written');
    }
    return pi ? pi.current() : entries;
  } finally {
    await file.close();
  }
}

// Share bounded offset indexes across OriginalConversations and AgentHandoff so
// multi-GB transcripts are indexed once per verified revision.
const cachedIndexes = new Map<string, Promise<SessionIndex>>();

export async function sessionIndex(source: NativeSource): Promise<SessionIndex> {
  return { schema: 'loopx_native_session_index_v1', source, receiver: null, entries: await indexMessages(source) };
}

export async function cachedSessionIndex(source: NativeSource): Promise<SessionIndex> {
  if ((await nativeSource(source, source.path)).revision !== source.revision) {
    cachedIndexes.delete(source.revision);
    throw new Error('Session is being written');
  }
  let index = cachedIndexes.get(source.revision);
  if (!index) {
    const oldest = cachedIndexes.keys().next().value;
    if (oldest && cachedIndexes.size >= 4) cachedIndexes.delete(oldest);
    index = sessionIndex(source);
    cachedIndexes.set(source.revision, index);
    index.catch(() => cachedIndexes.delete(source.revision));
  }
  const resolved = await index;
  if ((await nativeSource(source, source.path)).revision !== source.revision) {
    cachedIndexes.delete(source.revision);
    throw new Error('Session is being written');
  }
  return resolved;
}

function latestAnswer(entries: Entry[]) {
  for (let i = entries.length; i > 0; i--) if (entries[i - 1]!.role === 'agent') return i;
  return 0;
}

/** Check the source before creating a receiver. Only pin the offsets once its id is known. */
export async function prepareSession(source: NativeSource) {
  const index = await cachedSessionIndex(source);
  const latest = latestAnswer(index.entries);
  if (!latest) throw new Error('No readable answer in the original session');
  return { index, latest };
}

export async function pinSession(dir: string, prepared: Awaited<ReturnType<typeof prepareSession>>, receiver: string) {
  const { index, latest } = prepared;
  const json = JSON.stringify({ ...index, receiver });
  const ref = join(dir, digest(json) + '.json');
  await mkdir(dir, { recursive: true, mode: 0o700 });
  const tmp = join(dir, randomUUID() + '.tmp');
  try {
    await writeFile(tmp, json, { mode: 0o600, flag: 'wx' });
    await rename(tmp, ref);
  } finally {
    await rm(tmp, { force: true });
  }
  return { ref, latest, events: index.entries.length, turns: index.entries.at(-1)!.turn };
}

async function readEntry(file: FileHandle, source: NativeSource, entry: Entry): Promise<string> {
  if (entry.length <= 0 || entry.length > MAX_LINE || entry.start < 0 || entry.start + entry.length > source.bytes) throw new Error('Invalid range');
  const bytes = Buffer.alloc(entry.length);
  for (let n = 0; n < bytes.length;) {
    const { bytesRead } = await file.read(bytes, n, bytes.length - n, entry.start + n);
    if (!bytesRead) throw new Error('Original record unavailable');
    n += bytesRead;
  }
  if (digest(bytes) !== entry.digest) throw new Error('Original record changed');
  const record = message(source, JSON.parse(bytes.toString('utf8')));
  if (!record || record.role !== entry.role) throw new Error('Wrong record');
  return maskSecrets(record.text);
}

function pageNumber(value: number, max: number, min = 1) {
  if (!Number.isSafeInteger(value) || value < min || value > max) throw new Error('Invalid session cursor');
  return value;
}

/** Positions in a fixed session are 1-based. Only the selected page is read back from the host. */
export async function readSession(ref: string, query: SessionQuery) {
  const json = await readFile(ref, 'utf8');
  if (basename(ref) !== digest(json) + '.json') throw new Error('Invalid session reference');
  return querySession(JSON.parse(json), query, basename(ref));
}

export async function querySession({ schema, source, receiver, entries }: SessionIndex, query: SessionQuery, ref?: string) {
  if (schema !== 'loopx_native_session_index_v1' || !Array.isArray(entries)) throw new Error('Invalid session index');
  const file = await openSource(source);
  try {
    const base = { session_id: source.sessionId, receiver, revision: source.revision, updated_at: source.updatedAt,
      events: entries.length, latest_answer: latestAnswer(entries) };
    if (query.operation === 'locate') {
      return { ...base, operation: query.operation, host: source.host, agent_id: source.agentId, goal_id: source.goalId, goal_instance_id: source.goalInstanceId,
        turns: entries.at(-1)?.turn ?? 0, coverage: 'user and agent messages only' };
    }
    if (query.operation === 'read_slice') {
      const event = pageNumber(query.event, entries.length);
      const entry = entries[event - 1]!;
      const chars = [...await readEntry(file, source, entry)];
      const offset = pageNumber(query.offset ?? 0, chars.length - 1, 0);
      const text = chars.slice(offset, offset + 8000).join('');
      return { ...base, operation: query.operation, event, role: entry.role, turn: entry.turn, text, offset, nextOffset: offset + 8000 < chars.length ? offset + 8000 : null,
        read_ref: ref ? digest(JSON.stringify([ref, event, offset, text])) : undefined };
    }
    const needle = query.operation === 'search' ? query.text.trim().toLowerCase() : '';
    if (query.operation === 'search' && (!needle || needle.length > 256)) throw new Error('Invalid search text');
    const before = pageNumber(query.before ?? entries.length + 1, entries.length + 1);
    const hits = [];
    let i = before - 1;
    for (; i > 0 && hits.length < 8; i--) {
      const entry = entries[i - 1]!;
      const text = await readEntry(file, source, entry);
      const at = needle ? text.toLowerCase().indexOf(needle) : 0;
      if (at < 0) continue;
      const chars = [...text];
      const offset = Math.max(0, [...text.slice(0, at)].length - 100);
      hits.push({ event: i, turn: entry.turn, role: entry.role, at: entry.at, offset, preview: chars.slice(offset, offset + 420).join(''),
        truncated: offset > 0 || chars.length > 420 });
    }
    return { ...base, operation: query.operation, hits, nextBefore: i ? i + 1 : null };
  } finally {
    await file.close();
  }
}

// A managed executor change retains one append-only Chat journal. Use the same
// index and masking as native history, without saving a second transcript.
async function managedJournal(path: string, query: SessionQuery) {
  const dir = dirname(path);
  const metadata = join(dir, 'session.json');
  if (await realpath(path) !== path || await realpath(metadata) !== metadata) throw new Error('Redirected session');
  const file = await open(metadata, constants.O_RDONLY | constants.O_NOFOLLOW);
  let row;
  try {
    const st = await file.stat();
    if (!st.isFile() || st.size > 4 * 1024 * 1024) throw new Error('Invalid session metadata');
    row = JSON.parse(await file.readFile('utf8'));
  } finally {
    await file.close();
  }
  if (row?.schema_version !== 'loopx_chat_session_state_v1' || row.session_mode !== 'managed_runtime'
      || row.session_id !== basename(dir) || typeof row.managed_agent_id !== 'string' || !row.managed_agent_id
      || typeof row.goal_id !== 'string' || !row.goal_id || row.project_context || row.steward_context
      || (row.goal_instance_id != null && typeof row.goal_instance_id !== 'string')) throw new Error('Wrong session');
  const source = await nativeSource({ host: 'managed', sessionId: row.session_id, goalId: row.goal_id,
    goalInstanceId: row.goal_instance_id ?? null, agentId: row.managed_agent_id }, path);
  return querySession({ ...await sessionIndex(source), receiver: row.session_id }, query);
}

export async function sessionCommand([ref, operation, ...args]: string[]) {
  const n = (value?: string) => value === undefined ? undefined : /^\d+$/.test(value) ? Number(value) : NaN;
  try {
    const read = basename(ref) === 'messages.jsonl' ? managedJournal : readSession;
    if (operation === 'locate' && !args.length) return await read(ref, { operation });
    if (operation === 'timeline' && args.length <= 1) return await read(ref, { operation, before: n(args[0]) });
    if (operation === 'search' && args.length >= 1 && args.length <= 2) return await read(ref, { operation, text: args[0], before: n(args[1]) });
    if (operation === 'read_slice' && args.length >= 1 && args.length <= 2) {
      return await read(ref, { operation, event: n(args[0])!, offset: n(args[1]) });
    }
  } catch {
    throw new Error('Cannot read this session. Check the reference, original file and cursor.');
  }
  throw new Error('Use session REF locate | timeline [BEFORE] | search TEXT [BEFORE] | read_slice EVENT [OFFSET]');
}
