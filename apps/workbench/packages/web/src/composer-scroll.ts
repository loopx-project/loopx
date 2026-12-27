/**
 * Chrome-style composer collapse on conversation scroll.
 *
 * Reading history upward should give the transcript the space the floating
 * composer occupies; scrolling toward new content collapses it until the
 * user reaches the composer or focuses the input. Pure decision logic keeps
 * the gesture thresholds testable without a DOM.
 */

export const COMPOSER_SCROLL_THRESHOLD_PX = 12;

export interface ComposerScrollState {
  collapsed: boolean;
  lastScrollTop: number;
}

export function decideComposerCollapse(
  previous: ComposerScrollState,
  nextScrollTop: number,
  options: { userInitiated: boolean; focused: boolean; nearBottom: boolean },
): ComposerScrollState {
  if (!options.userInitiated || options.focused) {
    return { collapsed: false, lastScrollTop: nextScrollTop };
  }
  const delta = nextScrollTop - previous.lastScrollTop;
  if (Math.abs(delta) < COMPOSER_SCROLL_THRESHOLD_PX) {
    return previous;
  }
  if (delta > 0) {
    // Scrolling toward newer content: collapse only once the thread can
    // actually move; a bottom-anchored view has nowhere to scroll.
    return {
      collapsed: !options.nearBottom && nextScrollTop > COMPOSER_SCROLL_THRESHOLD_PX,
      lastScrollTop: nextScrollTop,
    };
  }
  // Scrolling back toward history always restores the composer.
  return { collapsed: false, lastScrollTop: nextScrollTop };
}
