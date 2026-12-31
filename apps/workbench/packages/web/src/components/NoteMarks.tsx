import { useEffect, useState, type RefObject } from 'react';
import { t } from '../i18n';
import { noteImageLabel, type Note, type NoteImage } from '../timeline';
import { NoteImageThumb } from './NoteImageThumb';
import { IconChevron, IconImage, IconQuote } from './icons';

export interface NoteMark {
  id: string;
  /** The note's number in the box, as the message will call it ("[注释 2]", which the daemon reads). */
  n: number;
  range: Range;
}

/** The highlight registered with the browser for noted passages; styled with ::highlight(loopx-note). */
const HIGHLIGHT = 'loopx-note';

interface Spot {
  id: string;
  n: number;
  top: number;
  left: number;
}

/**
 * Noted passages, marked where they stand in the conversation while their notes wait in the box:
 * the text tinted (the CSS Custom Highlight API, so the messages' own markup is left alone) and the
 * note's number at the end of it, like Codex. A passage whose message has re-rendered or scrolled
 * out of the thread's view simply shows no mark.
 */
export function NoteMarks({ marks, scrollerRef }: { marks: NoteMark[]; scrollerRef: RefObject<HTMLElement | null> }) {
  const [spots, setSpots] = useState<Spot[]>([]);

  useEffect(() => {
    const registry = typeof CSS !== 'undefined' ? (CSS as unknown as { highlights?: Map<string, unknown> }).highlights : undefined;
    const live = marks.filter((m) => m.range.startContainer.isConnected && m.range.endContainer.isConnected);
    if (registry && typeof Highlight !== 'undefined') {
      if (live.length) registry.set(HIGHLIGHT, new Highlight(...live.map((m) => m.range)));
      else registry.delete(HIGHLIGHT);
    }

    let raf = 0;
    const place = () => {
      cancelAnimationFrame(raf);
      raf = requestAnimationFrame(() => {
        setSpots(
          live.flatMap((m) => {
            const startEl = m.range.startContainer instanceof Element ? m.range.startContainer : m.range.startContainer.parentElement;
            const scroller = startEl?.closest<HTMLElement>('.chat-flow, .agent-panel-body, .thread-peek-body, .steward-messages, .scroller') ?? scrollerRef.current;
            const view = scroller?.getBoundingClientRect();
            // The scroller runs behind the glass top bar and composer; a number must not float over them.
            const style = scroller ? getComputedStyle(scroller) : undefined;
            const top = view ? view.top + Math.max(0, -parseFloat(style?.marginTop ?? '0') || 0) : 0;
            const bottom = view ? view.bottom - Math.max(0, -parseFloat(style?.marginBottom ?? '0') || 0) : 0;
            const rects = m.range.getClientRects();
            const last = rects[rects.length - 1];
            const mid = last ? last.top + last.height / 2 : 0;
            if (!last || !view || mid < top || mid > bottom) return [];
            return [{ id: m.id, n: m.n, top: last.top + last.height / 2, left: last.right }];
          }),
        );
      });
    };
    place();
    window.addEventListener('scroll', place, true);
    window.addEventListener('resize', place);
    return () => {
      cancelAnimationFrame(raf);
      window.removeEventListener('scroll', place, true);
      window.removeEventListener('resize', place);
      registry?.delete(HIGHLIGHT);
    };
  }, [marks, scrollerRef]);

  return (
    <>
      {spots.map((s) => (
        <span key={s.id} className="note-mark" style={{ top: s.top, left: s.left }} aria-hidden="true">
          {s.n}
        </span>
      ))}
    </>
  );
}

export interface SentNoteImage {
  name?: string;
  url?: string;
}

/**
 * The notes a message went out with: one quiet chip, opened to read them, like Codex. A quoted
 * picture is named on the chip and shown as a thumbnail that opens at full size; attached images
 * referenced via `附图：图片 N` show compact linked thumbnails that open the message gallery.
 */
export function SentNotes({ notes, images, loadFile, loadImage, onOpen, onOpenImage }: {
  notes: Note[];
  images?: readonly SentNoteImage[];
  loadFile?: (path: string) => Promise<Blob>;
  loadImage?: (id: string) => Promise<Blob>;
  onOpen?: (url: string, name: string, image: NoteImage) => void;
  onOpenImage?: (index: number) => void;
}) {
  const [open, setOpen] = useState(false);
  const singleImage = notes.length === 1 ? notes[0].image : undefined;
  const attachedCount = new Set(
    notes.flatMap((n) => (n.attachedImages ?? []).filter((num) => !images || (num >= 1 && num <= images.length))),
  ).size;
  const baseLabel = singleImage
    ? t('view.quotedImageChip', noteImageLabel(singleImage, t('composer.quotedImage')))
    : t('composer.notes', notes.length);
  const chipLabel = attachedCount > 0
    ? `${baseLabel} · ${t('composer.noteAttached', attachedCount)}`
    : baseLabel;
  return (
    <>
      <button type="button" className="notes-chip" aria-expanded={open} onClick={() => setOpen((v) => !v)}>
        {singleImage ? <IconImage size={12} /> : <IconQuote size={12} />}
        {chipLabel}
        <IconChevron size={12} open={open} />
      </button>
      {open && (
        <ol className="sent-notes">
          {notes.map((n, i) => {
            const imgLabel = n.image ? noteImageLabel(n.image, t('composer.quotedImage')) : '';
            const imgFile = n.image?.kind === 'file' ? n.image.path : n.image?.kind === 'url' ? n.image.url : n.file;
            const attached = n.attachedImages?.length ? n.attachedImages : null;
            const attachedList = attached ? attached.join(t('view.noteAttachedSep')) : '';
            const firstImageIndex = attached ? attached[0] - 1 : -1;
            const canOpenAttached = Boolean(onOpenImage && images && firstImageIndex >= 0 && firstImageIndex < images.length);
            const attachedThumbs = attached && images
              ? attached
                  .map((num) => ({ num, image: images[num - 1] }))
                  .filter((entry): entry is { num: number; image: SentNoteImage & { url: string } } => Boolean(entry.image?.url))
              : [];
            return (
              <li key={i} className={`note-strip${n.image ? ' has-thumb' : ''}`}>
                <span className="note-num">{i + 1}</span>
                {n.image && <NoteImageThumb image={n.image} loadFile={loadFile} loadImage={loadImage} onOpen={onOpen} />}
                <span className="note-body">
                  {imgFile && <span className="note-file" title={imgFile}>{imgFile}</span>}
                  {(n.quote || imgLabel) && <span className="note-quote">{n.quote || imgLabel}</span>}
                  {n.comment && <span className="note-comment">{n.comment}</span>}
                </span>
                {attached && (
                  <button
                    type="button"
                    className={`note-attached-chip${attachedThumbs.length ? ' with-thumbs' : ''}`}
                    disabled={!canOpenAttached}
                    aria-label={t('view.noteAttachedLabel', attachedList)}
                    title={canOpenAttached ? t('view.enlarge') : t('view.noteAttachedLabel', attachedList)}
                    onClick={() => canOpenAttached && onOpenImage?.(firstImageIndex)}
                  >
                    {attachedThumbs.length > 0 ? (
                      <span className="note-attached-thumbs">
                        {attachedThumbs.slice(0, 3).map((entry) => (
                          <img key={entry.num} src={entry.image.url} alt={entry.image.name ?? ''} draggable={false} />
                        ))}
                      </span>
                    ) : (
                      <IconImage size={11} />
                    )}
                    <span>{t('view.noteAttached', attachedList)}</span>
                  </button>
                )}
              </li>
            );
          })}
        </ol>
      )}
    </>
  );
}
