/**
 * Chrome-style composer collapse while reading conversation history.
 *
 * Conversations begin anchored at the bottom (`nearBottom = true`), so scrolling
 * away from the bottom to read earlier messages collapses the floating composer
 * and gives the transcript the full bottom area. Reaching the bottom again,
 * focusing/typing, opening a dock drawer/voice session, or tapping the restore
 * button brings the composer back. Programmatic scrolls (streaming tokens,
 * layout changes) preserve the current collapsed state instead of yanking the
 * composer open mid-read.
 */

export const COMPOSER_SCROLL_THRESHOLD_PX = 16;
export const COMPOSER_MIN_SCROLLABLE_PX = 160;

export interface ComposerScrollState {
  collapsed: boolean;
  lastScrollTop: number;
}

export interface ComposerScrollOptions {
  userInitiated: boolean;
  keepOpen: boolean;
  nearBottom: boolean;
  maxScrollTop: number;
}

export function decideComposerCollapse(
  previous: ComposerScrollState,
  nextScrollTop: number,
  options: ComposerScrollOptions,
): ComposerScrollState {
  const maxTop = Number.isFinite(options.maxScrollTop) ? Math.max(0, options.maxScrollTop) : 0;
  const clamped = Number.isFinite(nextScrollTop) ? Math.max(0, Math.min(nextScrollTop, maxTop)) : 0;

  if (options.keepOpen || options.nearBottom || maxTop < COMPOSER_MIN_SCROLLABLE_PX) {
    return { collapsed: false, lastScrollTop: clamped };
  }
  if (!options.userInitiated) {
    return { collapsed: previous.collapsed, lastScrollTop: clamped };
  }
  const delta = clamped - previous.lastScrollTop;
  if (Math.abs(delta) < COMPOSER_SCROLL_THRESHOLD_PX) {
    return previous;
  }
  return { collapsed: true, lastScrollTop: clamped };
}
