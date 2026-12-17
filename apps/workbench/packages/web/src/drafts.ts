import { readReferences, type ContextReference } from './context-references';
import type { AgentMention } from './api';
import type { Note, NoteImage } from './timeline';

/** The person backed out before sending; the draft remains, with no delivery failure. */
export class SendCancelled extends Error {}

/** Unsent words in a thread's box, kept on this device so a reload does not lose them. */
export interface StoredDraft {
  mentions?: AgentMention[];
  references?: ContextReference[];
  text: string;
  /** Passages noted for this message, in order: they are numbered when sent. */
  notes: Note[];
  /** When it was last typed in, so the oldest go first once there are too many. */
  at: number;
  /**
   * Set while the message is on its way out. A page reloaded before the send came back finds the
   * message here, and cannot know by itself whether it arrived; the thread can.
   */
  sending?: Sending;
}

/** A send in progress: the text the message goes as, and the user's latest turn in the thread when it set off (null: none). */
export interface Sending {
  text: string;
  after: string | null;
  delivery?: DraftSendIdentity;
}

export interface DraftSendIdentity {
  scope: string;
  id: string;
}

function readSending(value: unknown): Sending | undefined {
  const v = value as { text?: unknown; after?: unknown; delivery?: { scope?: unknown; id?: unknown } | null } | null;
  if (!v || typeof v !== 'object' || typeof v.text !== 'string') return undefined;
  const sending: Sending = { text: v.text, after: typeof v.after === 'string' ? v.after : null };
  const identity = v.delivery;
  if (identity && typeof identity.scope === 'string' && identity.scope.length > 0
      && typeof identity.id === 'string' && /^[a-f0-9]{32}$/.test(identity.id)) {
    sending.delivery = { scope: identity.scope, id: identity.id };
  }
  return sending;
}

export const DRAFTS_KEY = 'calli.drafts';

/** Enough for every thread in use; drafts left in threads long gone make room for new ones. */
export const MAX_DRAFTS = 50;

type Storage = Pick<globalThis.Storage, 'getItem' | 'setItem'>;

function readNoteImage(value: unknown): NoteImage | undefined {
  if (!value || typeof value !== 'object') return undefined;
  const v = value as { kind?: unknown; path?: unknown; id?: unknown; url?: unknown };
  if (v.kind === 'file' && typeof v.path === 'string' && v.path) return { kind: 'file', path: v.path };
  if (v.kind === 'attachment' && typeof v.id === 'string' && v.id) return { kind: 'attachment', id: v.id };
  if (v.kind === 'url' && typeof v.url === 'string' && /^https?:\/\//i.test(v.url)) return { kind: 'url', url: v.url };
  return undefined;
}

function readNotes(value: { notes?: unknown; quote?: unknown }): StoredDraft['notes'] {
  if (Array.isArray(value.notes)) {
    return value.notes
      .filter((n): n is { quote: string; comment?: unknown; file?: unknown; image?: unknown; reference?: unknown; source?: { threadId?: unknown; turnId?: unknown; elsewhere?: unknown } } => !!n && typeof n.quote === 'string')
      .map((n) => {
        const image = readNoteImage(n.image);
        return {
          quote: n.quote, comment: typeof n.comment === 'string' ? n.comment : '',
          ...(typeof n.file === 'string' && n.file ? { file: n.file } : {}),
          ...(image ? { image } : {}),
          ...(typeof n.source?.threadId === 'string' && typeof n.source.turnId === 'string' ? { source: { threadId: n.source.threadId, turnId: n.source.turnId, ...(n.source.elsewhere === true ? { elsewhere: true } : {}) } } : {}),
          ...(readReferences([n.reference])[0] ? { reference: readReferences([n.reference])[0] } : {}),
        };
      });
  }
  // Drafts saved before notes held a single quote.
  return typeof value.quote === 'string' ? [{ quote: value.quote, comment: '' }] : [];
}

export function readDrafts(storage: Storage): Record<string, StoredDraft> {
  try {
    const parsed = JSON.parse(storage.getItem(DRAFTS_KEY) ?? '{}') as unknown;
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return {};
    const out: Record<string, StoredDraft> = {};
    for (const [key, value] of Object.entries(parsed as Record<string, { text?: unknown; notes?: unknown; quote?: unknown; at?: unknown; sending?: unknown; mentions?: unknown; references?: unknown }>)) {
      if (value && typeof value.text === 'string') {
        const sending = readSending(value.sending);
        const references = readReferences(value.references);
        out[key] = { ...(references.length ? { references } : {}), ...(Array.isArray(value.mentions) ? { mentions: value.mentions.filter(m => m && typeof m.id === 'string' && typeof m.label === 'string' && ['agent', 'member'].includes(m.kind) && (m.cwd === undefined || typeof m.cwd === 'string')) } : {}), text: value.text, notes: readNotes(value), at: Number(value.at) || 0, ...(sending ? { sending } : {}) };
      }
    }
    return out;
  } catch {
    return {};
  }
}

export interface DraftContent {
  text: string;
  notes: readonly unknown[];
  images?: readonly unknown[];
  videos?: readonly unknown[];
  mentions?: readonly unknown[];
  references?: readonly unknown[];
}

/** Whether a draft holds anything unsent in the composer box. */
export function hasDraftContent(draft: DraftContent | null | undefined): boolean {
  return Boolean(
    draft && (
      draft.text.trim()
      || draft.notes.length
      || draft.images?.length
      || draft.videos?.length
      || draft.mentions?.length
      || draft.references?.length
    ),
  );
}

/** Keys of persisted drafts that currently hold unsent content. */
export function storedDraftKeys(storage: Storage): Set<string> {
  const keys = new Set<string>();
  for (const [key, value] of Object.entries(readDrafts(storage))) {
    if (hasDraftContent(value)) keys.add(key);
  }
  return keys;
}

/** Draft key a thread's composer uses on a given host (`null` for the hub's own host). */
export function threadDraftKey(threadId: string, hostId: string | null = null): string {
  return hostId ? `host:${hostId}:${threadId}` : threadId;
}

/** Keeps `draft` under `key`, or forgets it when there is nothing left to keep. */
export function writeDraft(storage: Storage, key: string, draft: { text: string; notes: StoredDraft['notes']; sending?: Sending; mentions?: AgentMention[]; references?: ContextReference[] } | null, now = Date.now()): void {
  const all = readDrafts(storage);
  if (hasDraftContent(draft) && draft) {
    all[key] = {
      text: draft.text,
      ...(draft.references?.length ? { references: draft.references } : {}),
      ...(draft.mentions?.length ? { mentions: draft.mentions } : {}),
      notes: draft.notes.map(({ quote, comment, file, image, source, reference }) => ({ quote, comment, ...(file ? { file } : {}), ...(image ? { image } : {}), ...(source ? { source } : {}), ...(reference ? { reference } : {}) })),
      at: now,
      ...(draft.sending !== undefined ? { sending: draft.sending } : {}),
    };
  } else if (key in all) delete all[key];
  else return;
  const kept = Object.entries(all)
    .sort((a, b) => b[1].at - a[1].at)
    .slice(0, MAX_DRAFTS);
  try {
    storage.setItem(DRAFTS_KEY, JSON.stringify(Object.fromEntries(kept)));
  } catch {
    // Storage full or unavailable: the draft still lasts until the page reloads.
  }
}
