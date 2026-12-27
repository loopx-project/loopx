export type TooltipPlacement = 'top' | 'bottom' | 'left';

export interface TooltipRect {
  left: number;
  top: number;
  right: number;
  bottom: number;
  width: number;
  height: number;
}

export interface TooltipElementAttrs {
  dataTooltip?: string | null;
  stashedTitle?: string | null;
  title?: string | null;
  ariaLabel?: string | null;
  ariaHaspopup?: string | null;
  ariaExpanded?: string | null;
}

export const ICON_TOOLTIP_SELECTOR = [
  '[data-tooltip]',
  'button.round-btn',
  'button.icon-btn:not(.topbar-plan)',
  'button.wb-rail-btn',
  'button.wb-rail-edge-toggle',
  'button.tool-btn.icon-only',
  'button.send-btn',
  'button.group-add',
  'button.row-more',
  'button.search-close',
  'button.attachment-remove',
  'button.queue-remove',
  '.message-action-control > button.quiet-btn',
  '.pop > button.quiet-btn',
  'button.sidebar-ws-more',
].join(', ');

export const STASHED_TITLE_ATTR = 'data-stashed-title';
export const HOVER_DELAY_MS = 180;
export const WARM_WINDOW_MS = 320;
export const WARM_DELAY_MS = 35;

/** Suppress hover tooltips while a button's own popup menu or popover is open. */
export function isPopupExpanded(attrs: Pick<TooltipElementAttrs, 'ariaHaspopup' | 'ariaExpanded'>): boolean {
  return Boolean(
    attrs.ariaHaspopup &&
    attrs.ariaHaspopup !== 'false' &&
    attrs.ariaExpanded === 'true',
  );
}

/** Resolve the visible tooltip copy for an icon-only control. */
export function resolveTooltipText(attrs: TooltipElementAttrs): string | null {
  if (isPopupExpanded(attrs)) return null;
  for (const candidate of [attrs.dataTooltip, attrs.stashedTitle, attrs.title, attrs.ariaLabel]) {
    const trimmed = candidate?.trim();
    if (trimmed) return trimmed;
  }
  return null;
}

/** Choose the natural side for a control based on the bar or rail it sits in. */
export function preferredTooltipPlacement(el: Pick<Element, 'closest'>): TooltipPlacement {
  if (el.closest('.wb-right-rail')) return 'left';
  if (el.closest('.sidebar-float, .composer')) return 'top';
  return 'bottom';
}

/** Keep sidebar icon tooltips neatly inside the sidebar column when they fit, instead of straddling the divider. */
export function resolveTooltipContainerBounds(
  el: Pick<Element, 'closest'>,
): { left: number; right: number } | undefined {
  const sidebar = el.closest('.sidebar, .sidebar-inner') as HTMLElement | null;
  if (!sidebar || typeof sidebar.getBoundingClientRect !== 'function') return undefined;
  const rect = sidebar.getBoundingClientRect();
  return rect.width > 0 ? { left: rect.left, right: rect.right } : undefined;
}

/** Position a floating tooltip near its anchor while clamping strictly inside the viewport (and sidebar column when fitting). */
export function computeTooltipPosition(
  anchor: TooltipRect,
  bubble: { width: number; height: number },
  viewport: { width: number; height: number },
  preferred: TooltipPlacement = 'bottom',
  containerBounds?: { left: number; right: number },
): { left: number; top: number; placement: TooltipPlacement } {
  const edge = 8;
  const gap = 7;
  const minX =
    containerBounds && bubble.width <= containerBounds.right - containerBounds.left - edge * 2
      ? Math.max(edge, containerBounds.left + edge)
      : edge;
  const maxX =
    containerBounds && bubble.width <= containerBounds.right - containerBounds.left - edge * 2
      ? Math.min(viewport.width - bubble.width - edge, containerBounds.right - bubble.width - edge)
      : Math.max(edge, viewport.width - bubble.width - edge);
  const maxY = Math.max(edge, viewport.height - bubble.height - edge);
  const clampX = (x: number) => Math.round(Math.max(minX, Math.min(x, Math.max(minX, maxX))));
  const clampY = (y: number) => Math.round(Math.max(edge, Math.min(y, maxY)));

  if (preferred === 'left' && anchor.left - gap - bubble.width >= edge) {
    return {
      left: Math.round(anchor.left - gap - bubble.width),
      top: clampY(anchor.top + anchor.height / 2 - bubble.height / 2),
      placement: 'left',
    };
  }

  const fitsBelow = anchor.bottom + gap + bubble.height <= viewport.height - edge;
  const fitsAbove = anchor.top - gap - bubble.height >= edge;

  if ((preferred === 'top' && fitsAbove) || (!fitsBelow && fitsAbove)) {
    return {
      left: clampX(anchor.left + anchor.width / 2 - bubble.width / 2),
      top: Math.round(anchor.top - gap - bubble.height),
      placement: 'top',
    };
  }

  return {
    left: clampX(anchor.left + anchor.width / 2 - bubble.width / 2),
    top: clampY(anchor.bottom + gap),
    placement: 'bottom',
  };
}
