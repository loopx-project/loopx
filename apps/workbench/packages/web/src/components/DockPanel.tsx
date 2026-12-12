import { useEffect, useLayoutEffect, useRef, useState, type PointerEvent, type ReactNode } from 'react';
import { t } from '../i18n';
import { clampWidth, savedWidth, WIDTH_KEY } from './FilesPanel';

function readDockWidth(widthKey: string, defaultWidth?: number): number {
  if (typeof window === 'undefined') return defaultWidth ?? 460;
  try {
    const saved = typeof localStorage !== 'undefined' ? Number(localStorage.getItem(widthKey)) : 0;
    if (saved > 0) return clampWidth(saved);
  } catch {
    // Storage may be restricted; fall back to the default width.
  }
  return clampWidth(defaultWidth ?? savedWidth());
}

/**
 * The column right of the conversation that everything opened from the overview goes into on a
 * computer: a page the agent wrote, one file's changes, the whole list of a group, or Goal details.
 * One panel at a time, dragged from its left edge and kept on this device, so the conversation
 * stays readable beside it. On a phone each of these is a page or drawer of its own.
 */
export function DockPanel({
  label,
  children,
  onDismiss,
  hidden = false,
  widthKey = WIDTH_KEY,
  defaultWidth,
  className,
  dataTestId,
}: {
  label: string;
  children: ReactNode;
  onDismiss?: () => void;
  hidden?: boolean;
  /** Optional device storage key when a panel wants its own remembered reading width. */
  widthKey?: string;
  /** Preferred initial width when nothing is saved under `widthKey` yet. */
  defaultWidth?: number;
  className?: string;
  dataTestId?: string;
}) {
  const [width, setWidth] = useState(() => readDockWidth(widthKey, defaultWidth));
  const panel = useRef<HTMLElement>(null);
  const hiddenRef = useRef(hidden); hiddenRef.current = hidden;
  useLayoutEffect(() => {
    if (!hidden) {
      setWidth(readDockWidth(widthKey, defaultWidth));
      panel.current?.querySelector<HTMLElement>('h1')?.focus({ preventScroll: true });
    }
  }, [hidden, widthKey, defaultWidth]);
  const dismiss = useRef(onDismiss);
  dismiss.current = onDismiss;
  useEffect(() => {
    if (typeof document === 'undefined') return;
    const key = (event: KeyboardEvent) => {
      if (hiddenRef.current || event.key !== 'Escape' || event.defaultPrevented || event.isComposing || document.querySelector('.dialog-scrim, .lightbox, .pop-panel:not(.overview-dock)')) return;
      if (dismiss.current) { event.preventDefault(); dismiss.current(); }
    };
    document.addEventListener('keydown', key);
    return () => document.removeEventListener('keydown', key);
  }, []);
  const startResize = (e: PointerEvent) => {
    e.preventDefault();
    const startX = e.clientX;
    const startW = width;
    const move = (ev: globalThis.PointerEvent) => setWidth(clampWidth(startW + startX - ev.clientX));
    const up = (ev: globalThis.PointerEvent) => {
      window.removeEventListener('pointermove', move);
      window.removeEventListener('pointerup', up);
      try { localStorage.setItem(widthKey, String(clampWidth(startW + startX - ev.clientX))); } catch { /* ignore */ }
    };
    window.addEventListener('pointermove', move);
    window.addEventListener('pointerup', up);
  };
  useEffect(() => {
    if (typeof window === 'undefined' || typeof document === 'undefined') return;
    const onResize = () => setWidth((w) => clampWidth(w));
    onResize();
    window.addEventListener('resize', onResize);
    const sidebar = document.querySelector('.shell > .sidebar');
    const observer = sidebar && typeof ResizeObserver !== 'undefined' ? new ResizeObserver(onResize) : null;
    if (observer && sidebar) observer.observe(sidebar);
    return () => { window.removeEventListener('resize', onResize); observer?.disconnect(); };
  }, []);
  return <aside ref={panel} hidden={hidden} className={`files-panel dock-panel${className ? ` ${className}` : ''}`} data-testid={dataTestId} style={{ width }} aria-label={label}>
    <div className="files-resize" onPointerDown={startResize} role="separator" aria-orientation="vertical" aria-label={t('common.resize')} />
    {children}
  </aside>;
}
