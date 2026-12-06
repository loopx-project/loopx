import { useEffect, useMemo, useRef, useState } from 'react';
import { pictureUrl } from '../images';
import { relativePath } from '../paths';
import { t } from '../i18n';
import type { LightboxImage } from './Lightbox';

export interface ImageStripProps {
  paths: readonly string[];
  roots: readonly string[];
  load: (path: string) => Promise<Blob>;
  onOpenGallery: (images: LightboxImage[], index: number) => void;
  /** 'answer' keeps a quiet missing-file record; 'fold' silently skips unreadable paths. */
  variant?: 'answer' | 'fold';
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
 * Renders 1 image at a restrained height (never blowing up mobile viewports) and
 * 2+ images as a compact single-row horizontally scrollable thumbnail strip (82px height).
 * Clicking any thumbnail opens the multi-image gallery Lightbox with the whole group.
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
    const out: Array<{ path: string; url: string; label: string; shortName: string }> = [];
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
    () => readyEntries.map((item) => ({ url: item.url, name: item.path, label: item.shortName })),
    [readyEntries],
  );

  if (readyEntries.length === 0 && missingPaths.length === 0) return null;

  const isStrip = readyEntries.length >= 2;
  const testId = variant === 'fold' ? 'fold-images' : 'file-images';

  return (
    <div
      className={`file-images${isStrip ? ' is-strip' : ' is-single'}${variant === 'fold' ? ' is-fold' : ''}`}
      data-testid={testId}
      data-image-count={readyEntries.length}
      role={isStrip ? 'list' : undefined}
      aria-label={isStrip ? t('lightbox.galleryCount', readyEntries.length) : undefined}
    >
      {readyEntries.map((entry, idx) =>
        isStrip ? (
          <figure key={entry.path} className="file-image-tile" role="listitem">
            <button
              type="button"
              className="file-image-tile-btn"
              data-testid="image-strip-tile"
              data-image-index={idx}
              title={entry.label}
              aria-label={t('view.enlargePath', entry.shortName)}
              onClick={() => onOpenGallery(galleryImages, idx)}
            >
              <img src={entry.url} alt={entry.shortName} loading="lazy" decoding="async" />
              <span className="file-image-tile-badge" aria-hidden="true">
                {idx + 1}/{readyEntries.length}
              </span>
              <span className="file-image-tile-cap" aria-hidden="true">
                {entry.shortName}
              </span>
            </button>
          </figure>
        ) : (
          <figure key={entry.path} className="file-image">
            <button
              type="button"
              data-testid="image-single-btn"
              onClick={() => onOpenGallery(galleryImages, idx)}
              aria-label={t('view.enlargePath', entry.path)}
              title={entry.label}
            >
              <img src={entry.url} alt={entry.shortName} loading="lazy" decoding="async" />
            </button>
          </figure>
        ),
      )}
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
