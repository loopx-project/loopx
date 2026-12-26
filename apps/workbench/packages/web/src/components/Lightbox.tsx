import { useCallback, useEffect, useLayoutEffect, useRef, useState, type MouseEvent, type PointerEvent } from 'react';
import { createPortal } from 'react-dom';
import { savePicture, savePictureAsPng } from '../images';
import { MAX_ZOOM, REST, fitted, panBy, zoomAt, type View } from '../zoom';
import { IconChevron, IconClose, IconDownload, IconMinus, IconPlus, IconQuote } from './icons';
import type { NoteImage } from '../timeline';
import { t } from '../i18n';

export interface LightboxImage {
  url: string;
  /** Original path or filename, used for download and tooltip. */
  name?: string;
  /** Compact display caption shown in the gallery header. */
  label?: string;
  /** How a quote of this picture names it; a picture without one cannot be quoted. */
  quoteImage?: NoteImage;
}

interface Props {
  url?: string;
  /** Trusted, themed Mermaid output. Mounted only while the viewer is open. */
  svg?: string;
  /** What the picture is called, for saving it. A path will do: its last part is used. */
  name?: string;
  /** Multi-image gallery list; when provided, enables prev/next buttons, arrow keys, swipe, and counter. */
  images?: readonly LightboxImage[];
  /** Starting 0-based index into `images`. */
  initialIndex?: number;
  /** Render via portal into document.body (default true); disable only in portal-less unit tests. */
  portal?: boolean;
  /** The picture on screen as a quote names it. A gallery carries this on each of its pictures. */
  quoteImage?: NoteImage;
  /** Quotes the picture on screen into the active composer. */
  onQuote?: (image: NoteImage) => void;
  /** Whether a picture is already quoted in the draft. */
  isQuoted?: (image: NoteImage) => boolean;
  onClose: () => void;
}

/** How far a pointer travels before it is dragging rather than tapping. */
const TAP_SLOP = 6;
/** Horizontal touch swipe distance required to advance to the adjacent gallery image. */
const SWIPE_THRESHOLD = 48;
/** One press of a zoom button, or of + and -. */
const STEP = 1.5;

function shortLabel(name?: string, label?: string): string {
  if (label) return label;
  if (!name) return '';
  const clean = name.replace(/\/+$/, '');
  const idx = clean.lastIndexOf('/');
  return idx >= 0 ? clean.slice(idx + 1) : clean;
}

/**
 * A picture (or multi-image gallery) at full size over everything. A tap closes it, as long as it
 * is not zoomed in. The wheel, a pinch or the buttons zoom towards the pointer; zoomed in, a drag
 * moves the picture. In gallery mode, Left/Right keys, side arrows, filmstrip thumbnails, and
 * horizontal touch swipes switch between images while keeping zoom and download intact.
 */
export function Lightbox({ url = '', svg, name, images, initialIndex = 0, quoteImage, onQuote, isQuoted, portal = true, onClose }: Props) {
  const gallery = !svg && images && images.length > 0 ? images : null;
  const clampIndex = useCallback(
    (idx: number) => (gallery ? Math.max(0, Math.min(idx, gallery.length - 1)) : 0),
    [gallery],
  );
  const [index, setIndex] = useState(() => clampIndex(initialIndex));
  useEffect(() => {
    setIndex(clampIndex(initialIndex));
  }, [initialIndex, clampIndex]);

  const activeImage = gallery ? gallery[clampIndex(index)] : undefined;
  const activeUrl = activeImage?.url ?? url;
  const activeName = activeImage?.name ?? name;
  const activeLabel = shortLabel(activeName, activeImage?.label);
  const isGallery = Boolean(gallery && gallery.length > 1);
  const safeIndex = clampIndex(index);
  const hasPrev = isGallery && safeIndex > 0;
  const hasNext = isGallery && gallery !== null && safeIndex < gallery.length - 1;
  const shownQuote = svg ? undefined : activeImage?.quoteImage ?? quoteImage;

  const [view, setView] = useState<View>(REST);
  const [swipeOffset, setSwipeOffset] = useState(0);
  /** Why the picture could not be saved, shown for a moment. */
  const [note, setNote] = useState<string | null>(null);
  const stageRef = useRef<HTMLDivElement>(null);
  const imgRef = useRef<HTMLImageElement>(null);
  const drawingRef = useRef<HTMLDivElement>(null);
  const natural = useRef({ width: 0, height: 0 });
  const isSvg = activeUrl.startsWith('data:image/svg+xml');
  const isVector = Boolean(svg) || isSvg;

  // The size the picture rests at, worked out from its shape and the room above the bar. Left to
  // the stylesheet, a drawing that names no size would come out small, or taller than the screen.
  const [rest, setRest] = useState<{ width: number; height: number } | null>(null);
  const actualScale = rest?.width ? Math.max(1, natural.current.width / rest.width) : 1;
  const maximum = svg ? Math.max(MAX_ZOOM, actualScale * 2) : MAX_ZOOM;
  const fit = () => {
    const img = imgRef.current;
    const stage = stageRef.current;
    const svgEl = drawingRef.current?.querySelector('svg');
    const vb = svgEl?.viewBox?.baseVal;
    let size = { width: img?.naturalWidth ?? 0, height: img?.naturalHeight ?? 0 };
    if (svgEl) {
      if (vb && vb.width > 0 && vb.height > 0) size = { width: vb.width, height: vb.height };
      else {
        const rect = svgEl.getBoundingClientRect?.();
        size = { width: rect?.width ?? 0, height: rect?.height ?? 0 };
      }
    }
    if (!stage || stage.clientWidth <= 0 || stage.clientHeight <= 0 || size.width <= 0 || size.height <= 0) return;
    natural.current = size;
    const next = fitted(size, { width: stage.clientWidth, height: stage.clientHeight }, isVector);
    if (next.width > 0 && next.height > 0) setRest(next);
  };
  const fitRef = useRef(fit);
  fitRef.current = fit;

  // Reset zoom and refit together before paint; a post-paint effect clearing `rest` would
  // overwrite the inline SVG measurement and leave `.lightbox-vector` permanently hidden.
  useLayoutEffect(() => {
    setView(REST);
    setSwipeOffset(0);
    setRest(null);
    fitRef.current();
  }, [svg, safeIndex, activeUrl]);
  useEffect(() => {
    const onResize = () => {
      fitRef.current();
      setView(REST);
    };
    window.addEventListener('resize', onResize);
    const stage = stageRef.current;
    const observer = stage && typeof ResizeObserver !== 'undefined'
      ? new ResizeObserver(() => fitRef.current())
      : null;
    observer?.observe(stage!);
    return () => {
      window.removeEventListener('resize', onResize);
      observer?.disconnect();
    };
  }, []);

  const goPrev = useCallback(() => {
    if (!gallery) return;
    setIndex((cur) => Math.max(0, cur - 1));
  }, [gallery]);

  const goNext = useCallback(() => {
    if (!gallery) return;
    setIndex((cur) => Math.min(gallery.length - 1, cur + 1));
  }, [gallery]);

  /** The picture's size at rest, and where its centre rests on screen. */
  const frame = () => {
    const img = drawingRef.current ?? imgRef.current;
    const stage = stageRef.current?.getBoundingClientRect();
    if (!img || !stage) return null;
    return { size: { width: img.offsetWidth, height: img.offsetHeight }, cx: stage.left + stage.width / 2, cy: stage.top + stage.height / 2 };
  };
  /** Zooms towards a point on screen, or the middle of the picture's place when none is given. */
  const zoom = (factor: number, at?: { x: number; y: number }) => {
    const f = frame();
    if (f) setView((v) => zoomAt(v, factor, at ? { x: at.x - f.cx, y: at.y - f.cy } : { x: 0, y: 0 }, f.size, maximum));
  };
  const zoomRef = useRef(zoom);
  zoomRef.current = zoom;
  const goPrevRef = useRef(goPrev);
  goPrevRef.current = goPrev;
  const goNextRef = useRef(goNext);
  goNextRef.current = goNext;

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); onClose(); }
      else if (e.key === 'ArrowLeft' && isGallery) { e.preventDefault(); e.stopPropagation(); goPrevRef.current(); }
      else if (e.key === 'ArrowRight' && isGallery) { e.preventDefault(); e.stopPropagation(); goNextRef.current(); }
      else if (e.key === 'Tab') {
        const buttons = [...(rootRef.current?.querySelectorAll<HTMLButtonElement>('button:not(:disabled)') ?? [])];
        const idx = buttons.indexOf(document.activeElement as HTMLButtonElement);
        e.preventDefault();
        buttons[(idx + (e.shiftKey ? -1 : 1) + buttons.length) % buttons.length]?.focus();
      }
      else if (e.key === '+' || e.key === '=') zoomRef.current(STEP);
      else if (e.key === '-') zoomRef.current(1 / STEP);
      else if (e.key === '0') setView(REST);
    };
    document.addEventListener('keydown', onKey, true);
    return () => document.removeEventListener('keydown', onKey, true);
  }, [onClose, isGallery]);

  // Not a React handler: the page must not scroll or zoom under the picture, and React's wheel
  // listeners are passive.
  const rootRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const previous = document.activeElement as HTMLElement | null;
    const overflow = document.body.style.overflow;
    document.body.style.overflow = 'hidden';
    rootRef.current?.querySelector<HTMLButtonElement>('.lightbox-close')?.focus();
    return () => { document.body.style.overflow = overflow; previous?.focus({ preventScroll: true }); };
  }, []);
  useEffect(() => {
    const root = rootRef.current;
    if (!root) return;
    const onWheel = (e: WheelEvent) => {
      e.preventDefault();
      // A trackpad pinch arrives as a wheel with ctrl held, in much smaller steps than a mouse wheel's.
      zoomRef.current(Math.exp(-e.deltaY * (e.ctrlKey ? 0.01 : 0.0015)), { x: e.clientX, y: e.clientY });
    };
    root.addEventListener('wheel', onWheel, { passive: false });
    return () => root.removeEventListener('wheel', onWheel);
  }, []);

  useEffect(() => {
    if (!note) return;
    const timer = setTimeout(() => setNote(null), 2400);
    return () => clearTimeout(timer);
  }, [note]);

  // Fingers and the mouse alike: one pointer drags (or swipes in gallery when unzoomed), two pinch.
  const pointers = useRef(new Map<number, { x: number; y: number }>());
  const gesture = useRef({ moved: false, onPicture: false, startX: 0, startY: 0, swiping: false });
  const lastTap = useRef<{ time: number; x: number; y: number } | null>(null);
  const onControls = (target: EventTarget) =>
    target instanceof Element &&
    target.closest('.lightbox-bar, .lightbox-close, .lightbox-nav, .lightbox-header, .lightbox-filmstrip') !== null;
  const spread = () => {
    const [a, b] = [...pointers.current.values()];
    return { distance: Math.hypot(a.x - b.x, a.y - b.y), x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 };
  };

  const onPointerDown = (e: PointerEvent<HTMLDivElement>) => {
    if (onControls(e.target) || (e.pointerType === 'mouse' && e.button !== 0)) return;
    if (pointers.current.size === 0) {
      gesture.current = {
        moved: false,
        onPicture: e.target === imgRef.current || !!drawingRef.current?.contains(e.target as Node),
        startX: e.clientX,
        startY: e.clientY,
        swiping: false,
      };
    }
    pointers.current.set(e.pointerId, { x: e.clientX, y: e.clientY });
    if (pointers.current.size > 1) { gesture.current.moved = true; gesture.current.swiping = false; setSwipeOffset(0); lastTap.current = null; }
    e.currentTarget.setPointerCapture?.(e.pointerId);
  };
  const onPointerMove = (e: PointerEvent<HTMLDivElement>) => {
    const last = pointers.current.get(e.pointerId);
    if (!last) return;
    const before = pointers.current.size === 2 ? spread() : null;
    pointers.current.set(e.pointerId, { x: e.clientX, y: e.clientY });
    const f = frame();
    if (before && f) {
      const now = spread();
      gesture.current.moved = true;
      if (before.distance > 0) {
        setView((v) => panBy(zoomAt(v, now.distance / before.distance, { x: before.x - f.cx, y: before.y - f.cy }, f.size, maximum), now.x - before.x, now.y - before.y, f.size));
      }
    } else if (pointers.current.size === 1) {
      const totalDx = e.clientX - gesture.current.startX;
      const totalDy = e.clientY - gesture.current.startY;
      // When unzoomed in gallery mode, horizontal swipe switches slides instead of panning.
      if (isGallery && view.scale <= 1) {
        if (!gesture.current.swiping && Math.abs(totalDx) >= TAP_SLOP && Math.abs(totalDx) > Math.abs(totalDy) * 1.15) {
          gesture.current.swiping = true;
          gesture.current.moved = true;
        }
        if (gesture.current.swiping) {
          const resisted =
            (totalDx > 0 && !hasPrev) || (totalDx < 0 && !hasNext)
              ? totalDx * 0.25
              : totalDx * 0.65;
          setSwipeOffset(Math.max(-160, Math.min(160, resisted)));
        }
        return;
      }
      if (!f) return;
      const dx = e.clientX - last.x;
      const dy = e.clientY - last.y;
      if (!gesture.current.moved && Math.hypot(dx, dy) < TAP_SLOP) {
        // Still within a tap: remember where the pointer started, so the slop is measured from there.
        pointers.current.set(e.pointerId, last);
        return;
      }
      gesture.current.moved = true;
      setView((v) => panBy(v, dx, dy, f.size));
    }
  };
  const onPointerEnd = (e: PointerEvent<HTMLDivElement>) => {
    if (gesture.current.swiping && e.type !== 'pointercancel') {
      const totalDx = e.clientX - gesture.current.startX;
      const totalDy = e.clientY - gesture.current.startY;
      if (Math.abs(totalDx) >= SWIPE_THRESHOLD && Math.abs(totalDx) > Math.abs(totalDy) * 1.15) {
        if (totalDx < 0 && hasNext) goNext();
        else if (totalDx > 0 && hasPrev) goPrev();
      }
    }
    gesture.current.swiping = false;
    setSwipeOffset(0);

    if (svg && pointers.current.has(e.pointerId) && !gesture.current.moved && e.type !== 'pointercancel') {
      const last = lastTap.current;
      if (last && Date.now() - last.time < 350 && Math.hypot(last.x - e.clientX, last.y - e.clientY) < 24) {
        if (view.scale > 1) setView(REST);
        else zoom(Math.max(2, actualScale), { x: e.clientX, y: e.clientY });
        lastTap.current = null;
      } else lastTap.current = { time: Date.now(), x: e.clientX, y: e.clientY };
    }
    if (e.type === 'pointercancel') { gesture.current.moved = true; lastTap.current = null; }
    pointers.current.delete(e.pointerId);
  };
  // The click that ends a press, not the release itself: closing on the release would leave the
  // click to land on whatever lies under the picture. A tap closes, unless it was a drag or landed
  // on a picture that is zoomed in.
  const onClick = (e: MouseEvent<HTMLDivElement>) => {
    e.stopPropagation();
    if (svg || onControls(e.target)) return;
    if (!gesture.current.moved && !(gesture.current.onPicture && view.scale > 1)) onClose();
  };

  const save = (how: (targetUrl: string, targetName?: string) => Promise<void>) => () => {
    how(activeUrl, activeName).catch(() => setNote(t('lightbox.saveFailed')));
  };

  const zoomed = view.scale > 1;
  const imgTransform = zoomed
    ? `translate(${view.x}px, ${view.y}px) scale(${view.scale})`
    : swipeOffset !== 0
      ? `translateX(${swipeOffset}px)`
      : undefined;

  const content = (
    <div
      ref={rootRef}
      className={`lightbox${svg ? ' lightbox-diagram' : ''}${zoomed ? ' zoomed' : ''}${isGallery ? ' is-gallery' : ''}`}
      role="dialog"
      aria-modal="true"
      aria-label={t(svg ? 'view.mermaid' : 'lightbox.image')}
      data-testid="lightbox-dialog"
      onPointerDown={onPointerDown}
      onPointerMove={onPointerMove}
      onPointerUp={onPointerEnd}
      onPointerCancel={onPointerEnd}
      onClick={onClick}
    >
      {(isGallery || activeLabel) && !svg && (
        <div className="lightbox-header" data-testid="lightbox-header">
          <span className="lightbox-filename" title={activeName ?? activeLabel} data-testid="lightbox-filename">
            {activeLabel}
          </span>
          {isGallery && gallery && (
            <span className="lightbox-counter" aria-live="polite" data-testid="lightbox-counter">
              {safeIndex + 1} / {gallery.length}
            </span>
          )}
        </div>
      )}
      <div className="lightbox-stage" ref={stageRef}>
        {isGallery && (
          <button
            type="button"
            className="lightbox-nav is-prev"
            data-testid="lightbox-prev"
            aria-label={t('lightbox.prev')}
            title={t('lightbox.prev')}
            disabled={!hasPrev}
            onClick={(e) => { e.stopPropagation(); goPrev(); }}
          >
            <IconChevron size={20} />
          </button>
        )}
        {svg ? <div ref={drawingRef} className="lightbox-vector"
          style={{ ...(rest ? { width: rest.width, height: rest.height } : { visibility: 'hidden' }), transform: `translate(${view.x}px, ${view.y}px) scale(${view.scale})` }}
          dangerouslySetInnerHTML={{ __html: svg }} /> : <img
          ref={imgRef}
          key={activeUrl}
          src={activeUrl}
          alt={activeLabel || t('lightbox.alt')}
          draggable={false}
          onLoad={fit}
          style={{
            ...(rest ? { width: rest.width, height: rest.height } : {}),
            ...(imgTransform ? { transform: imgTransform } : {}),
          }}
        />}
        {isGallery && (
          <button
            type="button"
            className="lightbox-nav is-next"
            data-testid="lightbox-next"
            aria-label={t('lightbox.next')}
            title={t('lightbox.next')}
            disabled={!hasNext}
            onClick={(e) => { e.stopPropagation(); goNext(); }}
          >
            <IconChevron size={20} />
          </button>
        )}
      </div>
      {isGallery && gallery && (
        <div className="lightbox-filmstrip" role="list" aria-label={t('lightbox.galleryCount', gallery.length)} data-testid="lightbox-filmstrip">
          {gallery.map((item, i) => (
            <button
              key={`${item.url}:${i}`}
              type="button"
              role="listitem"
              className={`lightbox-film-item${i === safeIndex ? ' is-active' : ''}`}
              aria-current={i === safeIndex ? 'true' : undefined}
              aria-label={shortLabel(item.name, item.label) || `${i + 1} / ${gallery.length}`}
              onClick={(e) => { e.stopPropagation(); setIndex(i); }}
            >
              <img src={item.url} alt="" draggable={false} />
            </button>
          ))}
        </div>
      )}
      <div className="lightbox-bar" role="toolbar" aria-label={t('lightbox.toolbar')}>
        {note && (
          <span className="lightbox-note" role="status">
            {note}
          </span>
        )}
        <button type="button" aria-label={t('lightbox.zoomOut')} title={t('lightbox.zoomOutKey')} disabled={!zoomed} onClick={() => zoom(1 / STEP)}>
          <IconMinus size={17} />
        </button>
        {svg ? <>
          <button type="button" onClick={() => setView(REST)}>{t('lightbox.fit')}</button>
          <button type="button" aria-label={t('lightbox.actual')} onClick={() => setView({ scale: actualScale, x: 0, y: 0 })}>{t('lightbox.percent', 100)}</button>
        </> : <button type="button" className="lightbox-scale" aria-label={t('lightbox.reset')} title={t('lightbox.resetKey')} disabled={!zoomed} onClick={() => setView(REST)}>
          {Math.round(view.scale * 100)}%
        </button>}
        <button type="button" aria-label={t('lightbox.zoomIn')} title={t('lightbox.zoomInKey')} disabled={view.scale >= maximum} onClick={() => zoom(STEP)}>
          <IconPlus size={17} />
        </button>
        {!svg && <>
        <span className="lightbox-sep" aria-hidden="true" />
        {isSvg ? (
          <>
            <button type="button" className="lightbox-save" aria-label={t('lightbox.svg')} title={t('lightbox.svg')} onClick={save(savePicture)}>
              <IconDownload size={16} /> SVG
            </button>
            <button type="button" className="lightbox-save" aria-label={t('lightbox.png')} title={t('lightbox.png')} onClick={save(savePictureAsPng)}>
              <IconDownload size={16} /> PNG
            </button>
          </>
        ) : (
          <button type="button" aria-label={t('common.download')} title={t('common.download')} onClick={save(savePicture)}>
            <IconDownload size={17} />
          </button>
        )}
        {onQuote && shownQuote && (
          <>
            <span className="lightbox-sep" aria-hidden="true" />
            <button
              type="button"
              className={`lightbox-quote${isQuoted?.(shownQuote) ? ' quoted' : ''}`}
              aria-label={t(isQuoted?.(shownQuote) ? 'lightbox.quoted' : 'view.quoteImage')}
              title={t(isQuoted?.(shownQuote) ? 'lightbox.quoted' : 'view.quoteImage')}
              onClick={() => {
                onQuote(shownQuote);
                onClose();
              }}
            >
              <IconQuote size={15} />
              <span>{t(isQuoted?.(shownQuote) ? 'lightbox.quoted' : 'lightbox.quote')}</span>
            </button>
          </>
        )}
        </>}
      </div>
      <button type="button" className="lightbox-close" aria-label={t('common.close')} onClick={onClose}>
        <IconClose size={18} />
      </button>
    </div>
  );

  return portal && typeof document !== 'undefined' && document.body ? createPortal(content, document.body) : content;
}
