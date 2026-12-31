import { createContext, useCallback, useEffect, useState } from 'react';
import { pictureUrl, savePicture } from '../images';
import { t } from '../i18n';
import { noteImageKey, noteImageLabel, type Note, type NoteImage } from '../timeline';
import { IconDownload, IconImage, IconQuote } from './icons';

export interface NoteImageLoaders {
  loadFile?: (path: string) => Promise<Blob>;
  loadImage?: (id: string) => Promise<Blob>;
}

export type LocalDraftNote = Note & { id: string };

/** Builds a lookup map from `noteImageKey(img)` to its 1-based note number in the current draft. */
export function quotedImageNumbersOf(notes: readonly Note[]): Map<string, number> {
  const map = new Map<string, number>();
  notes.forEach((n, index) => {
    if (!n.image) return;
    const key = noteImageKey(n.image);
    if (!map.has(key)) map.set(key, index + 1);
  });
  return map;
}

/**
 * How a picture inside a conversation is quoted into the composer, wherever it is drawn: one on
 * its own, a strip or grid tile, or one from the web. Reaches them through context, so the message
 * they sit in is not rendered again when the draft's quotes change.
 */
export const PictureQuotes = createContext<{
  /** Quotes an image out of the conversation into the active composer. */
  quoteImage?: (image: NoteImage) => void;
  /** Maps `noteImageKey(img)` -> 1-based note index in the active draft. */
  quotedImageNumbers?: Map<string, number>;
} | null>(null);

let imageNoteSeq = 0;

/** Creates a uniquely keyed draft note for a quoted image (safe against same-millisecond clicks). */
export function makeImageNote(image: NoteImage): LocalDraftNote & { nonce: number } {
  const nonce = ++imageNoteSeq;
  return { id: `note-img-${Date.now()}-${nonce}`, quote: '', comment: '', image, nonce };
}

/** Coordinates image quotes between a `ThreadView` and its paired `Composer` in secondary panels. */
export function useImageQuotes<T extends LocalDraftNote = LocalDraftNote>(
  externalNote?: (LocalDraftNote & { nonce: number }) | null,
  onExternalConsumed?: (id: string) => void,
  onNotes?: (notes: T[]) => void,
) {
  const [localNote, setLocalNote] = useState<(LocalDraftNote & { nonce: number }) | null>(null);
  const [dismissedExternal, setDismissedExternal] = useState<{ id: string; nonce: number } | null>(null);
  const [quotedImageNumbers, setQuotedImageNumbers] = useState<Map<string, number>>(() => new Map());
  const quoteImage = useCallback((image: NoteImage) => {
    setLocalNote(makeImageNote(image));
  }, []);
  // An external note is cleared by its owner (the App's signal) in the normal panels. A panel
  // that supplies a fixed note of its own dismisses it here once the composer has taken it, so
  // falling back to it does not add the same passage again after an image quote.
  const externalDismissed = externalNote && dismissedExternal?.id === externalNote.id && dismissedExternal.nonce === externalNote.nonce;
  const note = (localNote ?? (externalDismissed ? null : externalNote ?? null)) as (T & { nonce: number }) | null;
  const onNoteConsumed = useCallback((id: string) => {
    setLocalNote((cur) => (cur?.id === id ? null : cur));
    setDismissedExternal((cur) => {
      if (externalNote && externalNote.id === id) return { id, nonce: externalNote.nonce };
      return cur;
    });
    onExternalConsumed?.(id);
  }, [externalNote, onExternalConsumed]);
  const onNotesChange = useCallback((notes: T[]) => {
    setQuotedImageNumbers(quotedImageNumbersOf(notes));
    onNotes?.(notes);
  }, [onNotes]);
  return { quoteImage, quotedImageNumbers, note, onNoteConsumed, onNotesChange };
}

/**
 * Compact 34x34 preview thumbnail for a quoted image inside Composer `.notes` or `SentNotes`.
 * Lazily fetches thread files/attachments and revokes blob URLs cleanly on unmount.
 */
export function NoteImageThumb({
  image,
  loadFile,
  loadImage,
  onOpen,
}: {
  image: NoteImage;
  loadFile?: (path: string) => Promise<Blob>;
  loadImage?: (id: string) => Promise<Blob>;
  onOpen?: (url: string, name: string, image: NoteImage) => void;
}) {
  const [url, setUrl] = useState<string | null>(image.kind === 'url' ? image.url : null);
  const label = noteImageLabel(image, t('composer.quotedImage'));

  useEffect(() => {
    if (image.kind === 'url') {
      setUrl(image.url);
      return;
    }
    let alive = true;
    let owned: string | null = null;
    setUrl(null);
    const loader = image.kind === 'file' ? loadFile?.(image.path) : loadImage?.(image.id);
    if (!loader) return;
    loader
      .then((blob) => (image.kind === 'file' ? pictureUrl(blob) : URL.createObjectURL(blob)))
      .then((address) => {
        if (!alive) {
          if (address.startsWith('blob:')) URL.revokeObjectURL(address);
          return;
        }
        owned = address;
        setUrl(address);
      })
      .catch(() => {
        // Fallback icon stays visible when the original file is gone or unavailable.
      });
    return () => {
      alive = false;
      if (owned?.startsWith('blob:')) URL.revokeObjectURL(owned);
    };
  }, [image.kind, image.kind === 'file' ? image.path : image.kind === 'attachment' ? image.id : image.url, loadFile, loadImage]);

  return (
    <button
      type="button"
      className="note-thumb"
      disabled={!url || !onOpen}
      aria-label={t('preview.label', label)}
      title={url && onOpen ? t('view.enlarge') : label}
      onClick={() => url && onOpen?.(url, label, image)}
    >
      {url ? <img src={url} alt={label} draggable={false} /> : <IconImage size={15} />}
    </button>
  );
}

/**
 * Scheme A floating corner overlay for quotable images: frosted dark pill at bottom-left
 * (quote + optional download) plus a subtle numbered badge at top-right when currently quoted.
 */
export function ImageQuoteOverlay({
  quotedNumber,
  downloadUrl,
  downloadName,
  onQuote,
}: {
  quotedNumber?: number;
  downloadUrl?: string;
  downloadName?: string;
  onQuote: () => void;
}) {
  const quoted = quotedNumber !== undefined;
  return (
    <>
      {quoted && (
        <span className="img-quoted-badge" title={t('view.imageQuoted', quotedNumber)} aria-hidden="true">
          {quotedNumber}
        </span>
      )}
      <span className="img-quote-bar" role="toolbar" aria-label={t('lightbox.toolbar')}>
        <button
          type="button"
          className={`img-quote-btn${quoted ? ' quoted' : ''}`}
          aria-label={quoted ? t('view.imageQuoted', quotedNumber) : t('view.quoteImage')}
          title={quoted ? t('view.imageQuoted', quotedNumber) : t('view.quoteImage')}
          onClick={(e) => {
            e.stopPropagation();
            onQuote();
          }}
        >
          <IconQuote size={14} />
        </button>
        {downloadUrl && (
          <button
            type="button"
            className="img-dl-btn"
            aria-label={t('view.downloadImage')}
            title={t('view.downloadImage')}
            onClick={(e) => {
              e.stopPropagation();
              void savePicture(downloadUrl, downloadName).catch(() => undefined);
            }}
          >
            <IconDownload size={14} />
          </button>
        )}
      </span>
    </>
  );
}
