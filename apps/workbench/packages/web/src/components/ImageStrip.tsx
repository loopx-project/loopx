import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type RefObject,
  useContext,
} from 'react';
import { pictureUrl } from '../images';
import { relativePath } from '../paths';
import { t } from '../i18n';
import { noteImageKey, type NoteImage } from '../timeline';
import { ImageQuoteOverlay, PictureQuotes } from './NoteImageThumb';
import type { LightboxImage } from './Lightbox';

export interface ImageStripProps {
  paths: readonly string[];
  roots: readonly string[];
  load: (path: string) => Promise<Blob>;
  onOpenGallery: (images: LightboxImage[], index: number) => void;
  /** 'answer' keeps a quiet missing-file record; 'fold' silently skips unreadable paths. */
  variant?: 'answer' | 'fold';
}

export interface ScrollEdges {
  left: boolean;
  right: boolean;
}

export interface EdgeFadeState {
  edges: ScrollEdges;
  hiddenRightCount: number;
}

export interface AnswerGridLayout {
  columns: 2 | 3;
  shown: number;
  more: number;
  isFour: boolean;
}

/** Compact fold-strip heights (px): multi-image horizontal strip vs lone thumbnail. */
export const FOLD_TILE_HEIGHT = 64;
export const FOLD_SINGLE_HEIGHT = 88;
/** Default 4:3 placeholder aspect ratio before natural image dimensions load. */
export const FOLD_DEFAULT_RATIO = 4 / 3;
export const FOLD_MIN_RATIO = 1;
export const FOLD_MAX_RATIO = 1.78;
export const FOLD_TILE_GAP = 8;

/** Maximum square cells drawn in an answer multi-image grid before "+N" sits on cell 6. */
export const ANSWER_GRID_MAX_SHOWN = 6;

const EDGE_TOLERANCE_PX = 2;

interface ReadyEntry {
  path: string;
  url: string;
  label: string;
  shortName: string;
}

type TileState =
  | { status: 'loading' }
  | { status: 'ready'; url: string }
  | { status: 'error' };

function baseName(path: string): string {
  const clean = path.replace(/\/+$/, '');
  const idx = clean.lastIndexOf('/');
  return idx >= 0 ? clean.slice(idx + 1) : clean;
}

/**
 * Computes a fold thumbnail's width from its height and optional natural aspect ratio,
 * clamped to 1:1..1.78:1 (defaulting to 4:3 before natural dimensions load to prevent jump).
 */
export function computeFoldTileWidth(height: number, ratio?: number): number {
  const effective =
    typeof ratio === 'number' && Number.isFinite(ratio) && ratio > 0
      ? Math.max(FOLD_MIN_RATIO, Math.min(FOLD_MAX_RATIO, ratio))
      : FOLD_DEFAULT_RATIO;
  return Math.round(height * effective);
}

/**
 * Computes the square-grid geometry for 2+ answer images:
 * 2 -> 2-col, 3 -> 3-col, 4 -> 2x2, 5..6 -> 3x2, >6 -> 3x2 (6 shown, +more on cell 6).
 */
export function answerGridLayout(count: number): AnswerGridLayout {
  if (count <= 2) {
    return { columns: 2, shown: Math.max(0, count), more: 0, isFour: false };
  }
  if (count === 4) {
    return { columns: 2, shown: 4, more: 0, isFour: true };
  }
  const shown = Math.min(count, ANSWER_GRID_MAX_SHOWN);
  return {
    columns: 3,
    shown,
    more: Math.max(0, count - shown),
    isFour: false,
  };
}

/** Horizontal edge-fade CSS mask: 28px fade on the left, 44px fade on the right when overflowing. */
export function edgeMask(edges: ScrollEdges): string | undefined {
  if (edges.left && edges.right) {
    return 'linear-gradient(90deg, transparent, #000 28px, #000 calc(100% - 44px), transparent)';
  }
  if (edges.right) {
    return 'linear-gradient(90deg, #000 calc(100% - 44px), transparent)';
  }
  if (edges.left) {
    return 'linear-gradient(90deg, transparent, #000 28px)';
  }
  return undefined;
}

/**
 * Counts how many strip tiles are not completely visible past the scroll container's right edge.
 * Prefers live DOM bounding rects in browsers and falls back to computed tile widths in tests.
 */
export function countHiddenRightTiles(
  container: HTMLElement,
  tileWidths: readonly number[],
  gap = FOLD_TILE_GAP,
): number {
  const { scrollLeft, clientWidth, scrollWidth } = container;
  if (scrollLeft + clientWidth >= scrollWidth - EDGE_TOLERANCE_PX) return 0;

  if (typeof container.getBoundingClientRect === 'function') {
    const containerRect = container.getBoundingClientRect();
    if (containerRect.width > 0 && typeof container.querySelectorAll === 'function') {
      const tiles = container.querySelectorAll<HTMLElement>('[data-strip-tile]');
      if (tiles.length > 0) {
        let measured = false;
        let hidden = 0;
        for (const tile of tiles) {
          if (typeof tile.getBoundingClientRect !== 'function') continue;
          const rect = tile.getBoundingClientRect();
          if (rect.width <= 0) continue;
          measured = true;
          if (rect.right > containerRect.right + EDGE_TOLERANCE_PX) {
            hidden += 1;
          }
        }
        if (measured) return hidden;
      }
    }
  }

  if (clientWidth > 0 && tileWidths.length > 0) {
    const visibleRight = scrollLeft + clientWidth + EDGE_TOLERANCE_PX;
    let cursor = 0;
    let hidden = 0;
    for (let i = 0; i < tileWidths.length; i += 1) {
      const width = tileWidths[i] ?? 0;
      const rightEdge = cursor + width;
      if (rightEdge > visibleRight) hidden += 1;
      cursor = rightEdge + gap;
    }
    return hidden;
  }

  return 0;
}

/**
 * Tracks horizontal scroll overflow on `ref` across scroll events, container resizes, and content
 * changes, reporting left/right fade flags and how many tiles remain partially/fully past the right edge.
 */
export function useEdgeFade(
  ref: RefObject<HTMLElement | null>,
  tileWidths: readonly number[],
  deps: readonly unknown[],
): { edges: ScrollEdges; hiddenRightCount: number; measure: () => void } {
  const [state, setState] = useState<EdgeFadeState>({
    edges: { left: false, right: false },
    hiddenRightCount: 0,
  });
  const tileWidthsRef = useRef(tileWidths);
  tileWidthsRef.current = tileWidths;

  const measure = useCallback(() => {
    const el = ref.current;
    if (!el) return;
    const left = el.scrollLeft > EDGE_TOLERANCE_PX;
    const right = el.scrollLeft + el.clientWidth < el.scrollWidth - EDGE_TOLERANCE_PX;
    const hiddenRightCount = right ? countHiddenRightTiles(el, tileWidthsRef.current) : 0;
    setState((prev) =>
      prev.edges.left === left &&
      prev.edges.right === right &&
      prev.hiddenRightCount === hiddenRightCount
        ? prev
        : { edges: { left, right }, hiddenRightCount },
    );
  }, [ref]);

  useLayoutEffect(() => {
    measure();
    if (typeof requestAnimationFrame !== 'function') return;
    const raf = requestAnimationFrame(measure);
    return () => cancelAnimationFrame(raf);
  }, [measure, ...deps]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    const el = ref.current;
    if (!el || typeof ResizeObserver !== 'function') return;
    const ro = new ResizeObserver(() => measure());
    ro.observe(el);
    return () => ro.disconnect();
  }, [ref, measure, ...deps]); // eslint-disable-line react-hooks/exhaustive-deps

  return { edges: state.edges, hiddenRightCount: state.hiddenRightCount, measure };
}

function FoldImageStrip({
  entries,
  galleryImages,
  onOpenGallery,
}: {
  entries: readonly ReadyEntry[];
  galleryImages: LightboxImage[];
  onOpenGallery: (images: LightboxImage[], index: number) => void;
}) {
  const [ratios, setRatios] = useState<Record<string, number>>({});
  const quotedImageNumbers = useContext(PictureQuotes)?.quotedImageNumbers;
  const trackRef = useRef<HTMLDivElement>(null);
  const isSingle = entries.length === 1;
  const tileHeight = isSingle ? FOLD_SINGLE_HEIGHT : FOLD_TILE_HEIGHT;

  const tileWidths = useMemo(
    () => entries.map((entry) => computeFoldTileWidth(tileHeight, ratios[entry.path])),
    [entries, ratios, tileHeight],
  );
  const widthsKey = tileWidths.join(',');

  const { edges, hiddenRightCount, measure } = useEdgeFade(
    trackRef,
    tileWidths,
    [entries.length, widthsKey, isSingle],
  );

  const recordRatio = useCallback((path: string, naturalWidth: number, naturalHeight: number) => {
    if (naturalWidth <= 0 || naturalHeight <= 0) return;
    const nextRatio = naturalWidth / naturalHeight;
    setRatios((prev) => {
      const existing = prev[path];
      if (existing !== undefined && Math.abs(existing - nextRatio) < 0.01) return prev;
      return { ...prev, [path]: nextRatio };
    });
  }, []);

  const scrollTrack = useCallback(
    (direction: -1 | 1) => {
      const el = trackRef.current;
      if (!el) return;
      const step = Math.max(120, Math.round((el.clientWidth || 240) * 0.8));
      const delta = direction * step;
      if (typeof el.scrollBy === 'function') {
        el.scrollBy({ left: delta, behavior: 'smooth' });
        measure();
      } else {
        const maxLeft = Math.max(0, el.scrollWidth - el.clientWidth);
        el.scrollLeft = Math.max(0, Math.min(maxLeft, el.scrollLeft + delta));
        measure();
      }
    },
    [measure],
  );

  if (isSingle) {
    const entry = entries[0]!;
    return (
      <div
        className="file-images is-single is-fold"
        data-testid="fold-images"
        data-image-count={1}
      >
        <figure className="file-image-tile is-fold-single">
          <button
            type="button"
            className={`file-image-tile-btn${isQuoted(entry.path, quotedImageNumbers)}`}
            data-testid="image-strip-tile"
            data-image-index={0}
            title={entry.label}
            aria-label={t('view.enlargePath', entry.shortName)}
            style={{ width: tileWidths[0], height: FOLD_SINGLE_HEIGHT }}
            onClick={() => onOpenGallery(galleryImages, 0)}
          >
            <img
              src={entry.url}
              alt={entry.shortName}
              decoding="async"
              onLoad={(e) => recordRatio(entry.path, e.currentTarget.naturalWidth, e.currentTarget.naturalHeight)}
            />
          </button>
        </figure>
      </div>
    );
  }

  const mask = edgeMask(edges);
  const moreLabel =
    hiddenRightCount > 0 ? t('lightbox.moreImages', hiddenRightCount) : t('lightbox.scrollRight');

  return (
    <div
      className={`file-images is-strip is-fold${edges.left ? ' has-left-fade' : ''}${edges.right ? ' has-right-fade' : ''}`}
      data-testid="fold-images"
      data-image-count={entries.length}
    >
      <div
        ref={trackRef}
        className="file-images-track"
        data-testid="fold-images-track"
        role="list"
        aria-label={t('lightbox.galleryCount', entries.length)}
        onScroll={measure}
        style={mask ? { maskImage: mask, WebkitMaskImage: mask } : undefined}
      >
        {entries.map((entry, idx) => (
          <figure key={entry.path} className="file-image-tile" data-strip-tile="" role="listitem">
            <button
              type="button"
              className={`file-image-tile-btn${isQuoted(entry.path, quotedImageNumbers)}`}
              data-testid="image-strip-tile"
              data-image-index={idx}
              title={entry.label}
              aria-label={t('view.enlargePath', entry.shortName)}
              style={{ width: tileWidths[idx], height: FOLD_TILE_HEIGHT }}
              onClick={() => onOpenGallery(galleryImages, idx)}
            >
              <img
                src={entry.url}
                alt={entry.shortName}
                decoding="async"
                onLoad={(e) => recordRatio(entry.path, e.currentTarget.naturalWidth, e.currentTarget.naturalHeight)}
              />
            </button>
          </figure>
        ))}
      </div>
      {edges.left && (
        <button
          type="button"
          className="file-images-edge-btn is-prev"
          data-testid="image-strip-prev"
          aria-label={t('lightbox.scrollLeft')}
          title={t('lightbox.scrollLeft')}
          onClick={() => scrollTrack(-1)}
        >
          <span aria-hidden="true">‹</span>
        </button>
      )}
      {edges.right && (
        <button
          type="button"
          className={`file-images-edge-btn is-next${hiddenRightCount > 0 ? '' : ' is-icon-only'}`}
          data-testid="image-strip-more"
          data-hidden-count={hiddenRightCount}
          aria-label={moreLabel}
          title={moreLabel}
          onClick={() => scrollTrack(1)}
        >
          <span aria-hidden="true">{hiddenRightCount > 0 ? `+${hiddenRightCount} ›` : '›'}</span>
        </button>
      )}
    </div>
  );
}

/** What a tile's class names say while the draft quotes the picture in it. */
function isQuoted(path: string, quotedImageNumbers?: Map<string, number>): string {
  return quotedImageNumbers?.has(noteImageKey({ kind: 'file', path })) ? ' img-open is-quoted' : '';
}

/** One of an answer's pictures on its own: opened at full size, and quoted from its corner. */
function AnswerPicture({ entry, index, galleryImages, onOpenGallery }: {
  entry: ReadyEntry;
  index: number;
  galleryImages: LightboxImage[];
  onOpenGallery: (images: LightboxImage[], index: number) => void;
}) {
  const quotes = useContext(PictureQuotes);
  const quoteImage = quotes?.quoteImage;
  const quotedImageNumbers = quotes?.quotedImageNumbers;
  const [canOverlay, setCanOverlay] = useState(false);
  const ref: NoteImage = { kind: 'file', path: entry.path };
  const quotedNumber = quotedImageNumbers?.get(noteImageKey(ref));
  const open = (
    <figure className="file-image">
      <button
        type="button"
        className={`img-open${quotedNumber !== undefined ? ' is-quoted' : ''}`}
        data-testid="image-single-btn"
        onClick={() => onOpenGallery(galleryImages, index)}
        aria-label={t('view.enlargePath', entry.path)}
        title={entry.label}
      >
        <img
          src={entry.url}
          alt={entry.shortName}
          loading="lazy"
          decoding="async"
          onLoad={(e) => setCanOverlay(e.currentTarget.clientWidth >= 64 && e.currentTarget.clientHeight >= 56)}
        />
      </button>
    </figure>
  );
  if (!quoteImage) return open;
  return (
    <span className={`img-frame${quotedNumber !== undefined ? ' is-quoted' : ''}`}>
      {open}
      {(canOverlay || quotedNumber !== undefined) && (
        <ImageQuoteOverlay
          quotedNumber={quotedNumber}
          downloadUrl={entry.url}
          downloadName={entry.path}
          onQuote={() => quoteImage(ref)}
        />
      )}
    </span>
  );
}

function AnswerImageGroup({
  entries,
  missingPaths,
  roots,
  galleryImages,
  onOpenGallery,
}: {
  entries: readonly ReadyEntry[];
  missingPaths: readonly string[];
  roots: readonly string[];
  galleryImages: LightboxImage[];
  onOpenGallery: (images: LightboxImage[], index: number) => void;
}) {
  const isGrid = entries.length >= 2;
  const quotedImageNumbers = useContext(PictureQuotes)?.quotedImageNumbers;

  if (!isGrid) {
    return (
      <div
        className="file-images is-single"
        data-testid="file-images"
        data-image-count={entries.length}
      >
        {entries.map((entry, idx) => (
          <AnswerPicture key={entry.path} entry={entry} index={idx} galleryImages={galleryImages} onOpenGallery={onOpenGallery} />
        ))}
        {missingPaths.map((p) => (
          <figure key={p} className="file-image missing">
            <figcaption title={p}>
              {relativePath(p, [...roots])} · {t('view.imageFailed')}
            </figcaption>
          </figure>
        ))}
      </div>
    );
  }

  const layout = answerGridLayout(entries.length);
  const shownEntries = entries.slice(0, layout.shown);

  return (
    <div
      className="file-images is-grid"
      data-testid="file-images"
      data-image-count={entries.length}
      data-grid-columns={layout.columns}
    >
      <div
        className={`file-images-grid is-cols-${layout.columns}${layout.isFour ? ' is-four' : ''}`}
        data-testid="image-grid"
        role="list"
        aria-label={t('lightbox.galleryCount', entries.length)}
      >
        {shownEntries.map((entry, idx) => {
          const isOverflowCell = layout.more > 0 && idx === shownEntries.length - 1;
          const tileAriaLabel = isOverflowCell
            ? `${t('view.enlargePath', entry.shortName)} (${t('lightbox.moreImages', layout.more)})`
            : t('view.enlargePath', entry.shortName);
          return (
            <figure key={entry.path} className="file-image-grid-tile" role="listitem">
              <button
                type="button"
                className={`file-image-grid-btn${isQuoted(entry.path, quotedImageNumbers)}`}
                data-testid="image-grid-tile"
                data-image-index={idx}
                title={entry.label}
                aria-label={tileAriaLabel}
                onClick={() => onOpenGallery(galleryImages, idx)}
              >
                <img src={entry.url} alt={entry.shortName} loading="lazy" decoding="async" />
                {isOverflowCell && (
                  <span
                    className="file-image-grid-more"
                    data-testid="image-grid-overflow"
                    aria-label={t('lightbox.moreImages', layout.more)}
                  >
                    +{layout.more}
                  </span>
                )}
              </button>
            </figure>
          );
        })}
      </div>
      {missingPaths.map((p) => (
        <figure key={p} className="file-image missing">
          <figcaption title={p}>
            {relativePath(p, [...roots])} · {t('view.imageFailed')}
          </figcaption>
        </figure>
      ))}
    </div>
  );
}

/**
 * Renders work-fold images as a compact horizontal strip with dynamic edge fade and a single
 * frosted-glass overflow cue, and answer images as a restrained single photo or compact square
 * grid (max 6 cells, "+more" overlay on cell 6) opening the complete gallery in Lightbox.
 */
export function ImageStrip({ paths, roots, load, onOpenGallery, variant = 'answer' }: ImageStripProps) {
  const [tiles, setTiles] = useState<Record<string, TileState>>({});
  const urlsRef = useRef<Map<string, string>>(new Map());
  const pathKey = paths.join('\0');

  useEffect(() => {
    let alive = true;
    const activeSet = new Set(paths);

    // Revoke object URLs for paths no longer in this strip.
    for (const [oldPath, oldUrl] of urlsRef.current.entries()) {
      if (!activeSet.has(oldPath)) {
        if (oldUrl.startsWith('blob:')) URL.revokeObjectURL(oldUrl);
        urlsRef.current.delete(oldPath);
      }
    }

    setTiles((prev) => {
      const next: Record<string, TileState> = {};
      for (const p of paths) {
        next[p] = prev[p] ?? { status: 'loading' };
      }
      return next;
    });

    for (const p of paths) {
      if (urlsRef.current.has(p)) {
        setTiles((prev) => ({ ...prev, [p]: { status: 'ready', url: urlsRef.current.get(p)! } }));
        continue;
      }
      void load(p)
        .then(pictureUrl)
        .then((address) => {
          if (!alive) {
            if (address.startsWith('blob:')) URL.revokeObjectURL(address);
            return;
          }
          const prevUrl = urlsRef.current.get(p);
          if (prevUrl && prevUrl !== address && prevUrl.startsWith('blob:')) URL.revokeObjectURL(prevUrl);
          urlsRef.current.set(p, address);
          setTiles((prev) => ({ ...prev, [p]: { status: 'ready', url: address } }));
        })
        .catch(() => {
          if (alive) setTiles((prev) => ({ ...prev, [p]: { status: 'error' } }));
        });
    }

    return () => {
      alive = false;
    };
  }, [pathKey, load]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(
    () => () => {
      for (const url of urlsRef.current.values()) {
        if (url.startsWith('blob:')) URL.revokeObjectURL(url);
      }
      urlsRef.current.clear();
    },
    [],
  );

  const readyEntries = useMemo(() => {
    const out: ReadyEntry[] = [];
    for (const p of paths) {
      const state = tiles[p];
      if (state?.status === 'ready') {
        out.push({
          path: p,
          url: state.url,
          label: relativePath(p, [...roots]),
          shortName: baseName(p),
        });
      }
    }
    return out;
  }, [paths, tiles, roots]);

  const missingPaths = useMemo(
    () => (variant === 'answer' ? paths.filter((p) => tiles[p]?.status === 'error') : []),
    [paths, tiles, variant],
  );

  const galleryImages = useMemo<LightboxImage[]>(
    () => readyEntries.map((item) => ({ url: item.url, name: item.path, label: item.shortName, quoteImage: { kind: 'file', path: item.path } })),
    [readyEntries],
  );

  if (readyEntries.length === 0 && missingPaths.length === 0) return null;

  if (variant === 'fold') {
    if (readyEntries.length === 0) return null;
    return (
      <FoldImageStrip
        entries={readyEntries}
        galleryImages={galleryImages}
        onOpenGallery={onOpenGallery}
      />
    );
  }

  return (
    <AnswerImageGroup
      entries={readyEntries}
      missingPaths={missingPaths}
      roots={roots}
      galleryImages={galleryImages}
      onOpenGallery={onOpenGallery}
    />
  );
}
