import type { KeyboardEvent } from 'react';
import type { PreparedImage } from '../images';
import { noteImageKey, type Note } from '../timeline';

/** A passage noted for the next message. The id ties it to its highlight in the conversation. */
export interface DraftNote extends Note {
  id: string;
  /** Draft-local image ids bound to this note. */
  attachedImageIds?: string[];
  /** Newly attached images carried in from SelectionMenu until the composer merges them into draft images. */
  pendingImages?: PreparedImage[];
}

export interface DraftImageLike {
  id: string;
  previewUrl?: string;
}

export const DEFAULT_MAX_DRAFT_IMAGES = 4;

export const isImeComposing = (event: Pick<KeyboardEvent<HTMLElement>, 'nativeEvent'>): boolean =>
  event.nativeEvent.isComposing || event.nativeEvent.keyCode === 229;

export interface NoteEditSession {
  id: string | null;
  comment: string;
  canceled: boolean;
  composing: boolean;
}

export const EMPTY_NOTE_EDIT: NoteEditSession = { id: null, comment: '', canceled: false, composing: false };

export function applyNoteComment<T extends Pick<DraftNote, 'id' | 'comment'>>(
  notes: readonly T[],
  id: string,
  rawComment: string,
): { notes: T[]; changed: boolean } {
  const trimmed = rawComment.trim();
  const target = notes.find((value) => value.id === id);
  if (!target || target.comment === trimmed) return { notes: [...notes], changed: false };
  return {
    notes: notes.map((value) => (value.id === id ? { ...value, comment: trimmed } : value)),
    changed: true,
  };
}

export function beginNoteEdit<T extends Pick<DraftNote, 'id' | 'comment'>>(
  notes: readonly T[],
  session: NoteEditSession,
  targetId: string,
): { notes: T[]; changed: boolean; session: NoteEditSession } {
  const committed = session.id && session.id !== targetId
    ? applyNoteComment(notes, session.id, session.comment)
    : { notes: [...notes], changed: false };
  const target = committed.notes.find((value) => value.id === targetId);
  if (!target) return { ...committed, session: EMPTY_NOTE_EDIT };
  return {
    ...committed,
    session: { id: target.id, comment: target.comment, canceled: false, composing: false },
  };
}

export function commitNoteEditSession<T extends Pick<DraftNote, 'id' | 'comment'>>(
  notes: readonly T[],
  session: NoteEditSession,
  targetId?: string,
): { notes: T[]; changed: boolean; session: NoteEditSession } {
  if (!session.id || (targetId !== undefined && session.id !== targetId)) {
    return { notes: [...notes], changed: false, session };
  }
  if (session.canceled) {
    return { notes: [...notes], changed: false, session: EMPTY_NOTE_EDIT };
  }
  const applied = applyNoteComment(notes, session.id, session.comment);
  return { ...applied, session: EMPTY_NOTE_EDIT };
}

export function cancelNoteEditSession(session: NoteEditSession): NoteEditSession {
  return session.id ? { id: null, comment: '', canceled: true, composing: false } : EMPTY_NOTE_EDIT;
}

export function classifyNoteEditKey(
  event: Pick<KeyboardEvent<HTMLElement>, 'key' | 'nativeEvent'>,
  composing: boolean,
): 'commit' | 'cancel' | 'ignore' {
  if (composing || isImeComposing(event)) return 'ignore';
  if (event.key === 'Enter') return 'commit';
  if (event.key === 'Escape') return 'cancel';
  return 'ignore';
}

/** Merges a note (with any images carried from SelectionMenu) into the draft's notes and image list. */
export function addNoteWithImages<T extends DraftImageLike = PreparedImage>(
  currentNotes: readonly DraftNote[],
  currentImages: readonly T[],
  incoming: DraftNote,
  maxImages = DEFAULT_MAX_DRAFT_IMAGES,
  preparingCount = 0,
  incomingImages?: readonly T[],
): {
  notes: DraftNote[];
  images: T[];
  addedNote: boolean;
  droppedCount: number;
  rejectedUrls: string[];
} {
  const { pendingImages, ...clean } = incoming;
  const pending = (incomingImages ?? (pendingImages as readonly T[] | undefined)) ?? [];
  const dupImage = clean.image && !clean.comment.trim()
    && currentNotes.some((existing) => existing.image && !existing.comment.trim() && noteImageKey(existing.image) === noteImageKey(clean.image!));
  if (dupImage || currentNotes.some((existing) => existing.id === clean.id)) {
    return {
      notes: [...currentNotes],
      images: [...currentImages],
      addedNote: false,
      droppedCount: 0,
      rejectedUrls: pending
        .filter((img) => !currentImages.some((cur) => cur.id === img.id) && img.previewUrl)
        .map((img) => img.previewUrl!),
    };
  }
  const existingIds = new Set(currentImages.map((img) => img.id));
  const incomingPending = pending.filter((img) => !existingIds.has(img.id));
  const room = Math.max(0, maxImages - currentImages.length - preparingCount);
  const accepted = incomingPending.slice(0, room);
  const dropped = incomingPending.slice(room);
  const alreadyBound = pending.filter((img) => existingIds.has(img.id)).map((img) => img.id);
  const boundIds = [...new Set([...(clean.attachedImageIds ?? []), ...alreadyBound, ...accepted.map((img) => img.id)])];
  const nextNote: DraftNote = {
    ...clean,
    ...(boundIds.length ? { attachedImageIds: boundIds } : {}),
  };
  return {
    notes: [...currentNotes, nextNote],
    images: accepted.length ? [...currentImages, ...accepted] : [...currentImages],
    addedNote: true,
    droppedCount: dropped.length,
    rejectedUrls: dropped.filter((img) => img.previewUrl).map((img) => img.previewUrl!),
  };
}

/** Removes an image from the draft image list and strips its binding from every DraftNote. */
export function removeDraftImage<T extends Pick<DraftImageLike, 'id'>>(
  notes: readonly DraftNote[],
  images: readonly T[],
  imageId: string,
): { notes: DraftNote[]; images: T[]; removed: T | undefined } {
  const removed = images.find((img) => img.id === imageId);
  const nextImages = images.filter((img) => img.id !== imageId);
  const nextNotes = notes.map((note) => {
    if (!note.attachedImageIds?.includes(imageId)) return note;
    const filtered = note.attachedImageIds.filter((id) => id !== imageId);
    if (filtered.length) return { ...note, attachedImageIds: filtered };
    const { attachedImageIds: _dropped, ...rest } = note;
    return rest;
  });
  return { notes: nextNotes, images: nextImages, removed };
}

/** Removes a DraftNote and any images that were bound solely to that note. */
export function removeDraftNote<T extends Pick<DraftImageLike, 'id'>>(
  notes: readonly DraftNote[],
  images: readonly T[],
  targetNoteId: string,
): { notes: DraftNote[]; images: T[]; removedImages: T[] } {
  const target = notes.find((note) => note.id === targetNoteId);
  const nextNotes = notes.filter((note) => note.id !== targetNoteId);
  const boundToTarget = new Set(target?.attachedImageIds ?? []);
  if (boundToTarget.size === 0) {
    return { notes: nextNotes, images: [...images], removedImages: [] };
  }
  const stillBound = new Set(nextNotes.flatMap((note) => note.attachedImageIds ?? []));
  const toRemove = new Set([...boundToTarget].filter((id) => !stillBound.has(id)));
  if (toRemove.size === 0) {
    return { notes: nextNotes, images: [...images], removedImages: [] };
  }
  return {
    notes: nextNotes,
    images: images.filter((img) => !toRemove.has(img.id)),
    removedImages: images.filter((img) => toRemove.has(img.id)),
  };
}

/** Computes 1-based attachedImages indices against the final outgoing image order. */
export function resolveDraftNotesForSend<T extends Pick<DraftImageLike, 'id'>>(
  notes: readonly DraftNote[],
  images: readonly T[],
): Note[] {
  const indexById = new Map<string, number>();
  images.forEach((img, idx) => indexById.set(img.id, idx + 1));
  return notes.map((note) => {
    const { id: _id, attachedImageIds, pendingImages: _pending, attachedImages: _stale, ...rest } = note;
    const attachedImages = [...new Set(
      (attachedImageIds ?? [])
        .map((imgId) => indexById.get(imgId))
        .filter((n): n is number => n !== undefined),
    )].sort((a, b) => a - b);
    return {
      ...rest,
      ...(attachedImages.length ? { attachedImages } : {}),
    };
  });
}
