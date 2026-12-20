import { useEffect, useLayoutEffect, useRef, useState, type CSSProperties } from 'react';
import { createPortal } from 'react-dom';
import {
  computeTooltipPosition,
  HOVER_DELAY_MS,
  ICON_TOOLTIP_SELECTOR,
  preferredTooltipPlacement,
  resolveTooltipContainerBounds,
  resolveTooltipText,
  STASHED_TITLE_ATTR,
  type TooltipPlacement,
  WARM_DELAY_MS,
  WARM_WINDOW_MS,
} from '../icon-tooltip';

interface ActiveTip {
  anchor: HTMLElement;
  text: string;
}

const HIDDEN_STYLE: CSSProperties = {
  left: -9999,
  top: -9999,
  visibility: 'hidden',
};

function findTooltipTarget(target: EventTarget | null): HTMLElement | null {
  return target instanceof Element ? target.closest<HTMLElement>(ICON_TOOLTIP_SELECTOR) : null;
}

function readElementTooltip(el: HTMLElement): string | null {
  return resolveTooltipText({
    dataTooltip: el.getAttribute('data-tooltip'),
    stashedTitle: el.getAttribute(STASHED_TITLE_ATTR),
    title: el.getAttribute('title'),
    ariaLabel: el.getAttribute('aria-label'),
    ariaHaspopup: el.getAttribute('aria-haspopup'),
    ariaExpanded: el.getAttribute('aria-expanded'),
  });
}

function stashNativeTitle(el: HTMLElement): void {
  const current = el.getAttribute('title');
  if (current !== null) {
    el.setAttribute(STASHED_TITLE_ATTR, current);
    el.removeAttribute('title');
  }
}

function restoreNativeTitle(el: HTMLElement | null): void {
  if (!el) return;
  const stashed = el.getAttribute(STASHED_TITLE_ATTR);
  if (stashed !== null) {
    if (!el.hasAttribute('title')) el.setAttribute('title', stashed);
    el.removeAttribute(STASHED_TITLE_ATTR);
  }
}

/**
 * Shared floating tooltip layer for icon-only controls across Workbench.
 *
 * Shows a crisp, theme-aware hint on fine-pointer hover and `:focus-visible` keyboard focus,
 * suppresses duplicate OS native `title` popups while hovered, and stays completely inert on touch.
 */
export function IconTooltipLayer() {
  const [tip, setTip] = useState<ActiveTip | null>(null);
  const [style, setStyle] = useState<CSSProperties>(HIDDEN_STYLE);
  const [placement, setPlacement] = useState<TooltipPlacement>('bottom');
  const bubbleRef = useRef<HTMLDivElement>(null);
  const hoveredRef = useRef<HTMLElement | null>(null);
  const focusedRef = useRef<HTMLElement | null>(null);
  const timerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const observerRef = useRef<MutationObserver | null>(null);
  const visibleRef = useRef(false);
  const lastClosedAtRef = useRef(-Infinity);

  useEffect(() => {
    if (typeof document === 'undefined' || typeof window === 'undefined') return;

    const canHover = () => window.matchMedia?.('(hover: hover)').matches ?? false;

    const clearTimer = () => {
      if (timerRef.current !== null) {
        clearTimeout(timerRef.current);
        timerRef.current = null;
      }
    };

    const disconnectObserver = () => {
      observerRef.current?.disconnect();
      observerRef.current = null;
    };

    const closeTip = () => {
      document.removeEventListener('pointermove', trackGap);
      if (visibleRef.current) {
        lastClosedAtRef.current = performance.now();
        visibleRef.current = false;
      }
      setTip((prev) => (prev ? null : prev));
    };

    // Watch only the space between the two surfaces. A transparent overlay
    // would steal clicks from nearby controls, and a timeout penalizes slow readers.
    function inGap(e: PointerEvent): boolean {
      const anchor = hoveredRef.current;
      const bubble = bubbleRef.current;
      if (!visibleRef.current || !anchor?.isConnected || !bubble) return false;
      const a = anchor.getBoundingClientRect();
      const b = bubble.getBoundingClientRect();
      const { clientX: x, clientY: y } = e;
      if (bubble.dataset.placement === 'left') {
        return x >= b.right && x <= a.left && y >= Math.min(a.top, b.top) && y <= Math.max(a.bottom, b.bottom);
      }
      const above = bubble.dataset.placement === 'top';
      return y >= (above ? b.bottom : a.bottom) && y <= (above ? a.top : b.top)
        && x >= Math.min(a.left, b.left) && x <= Math.max(a.right, b.right);
    }

    function trackGap(e: PointerEvent) {
      if (e.pointerType === 'mouse' && !inGap(e)) releaseHover();
    }

    const releaseHover = () => {
      clearTimer();
      disconnectObserver();
      restoreNativeTitle(hoveredRef.current);
      hoveredRef.current = null;
      focusedRef.current = null;
      closeTip();
    };

    const watchAnchor = (el: HTMLElement) => {
      disconnectObserver();
      const obs = new MutationObserver(() => {
        if (!el.isConnected) {
          releaseHover();
          return;
        }
        if (hoveredRef.current === el && el.hasAttribute('title')) {
          stashNativeTitle(el);
        }
        const updated = readElementTooltip(el);
        if (!updated) {
          clearTimer();
          closeTip();
          return;
        }
        if (visibleRef.current) {
          setTip((prev) => (prev && prev.anchor === el && prev.text !== updated ? { anchor: el, text: updated } : prev));
        }
      });
      obs.observe(el, {
        attributes: true,
        attributeFilter: ['title', 'aria-label', 'data-tooltip', 'aria-expanded'],
      });
      observerRef.current = obs;
    };

    const onPointerOver = (e: PointerEvent) => {
      if (e.pointerType !== 'mouse' || !canHover()) return;
      const target = findTooltipTarget(e.target);
      const overTip = e.target instanceof Node && bubbleRef.current?.contains(e.target);
      if (!target && !overTip && inGap(e)) return;
      document.removeEventListener('pointermove', trackGap);
      if (overTip || target === hoveredRef.current) return;

      clearTimer();
      disconnectObserver();
      restoreNativeTitle(hoveredRef.current);
      hoveredRef.current = target;

      if (!target) {
        closeTip();
        return;
      }

      stashNativeTitle(target);
      watchAnchor(target);
      const text = readElementTooltip(target);
      if (!text) {
        closeTip();
        return;
      }

      const warm = visibleRef.current || performance.now() - lastClosedAtRef.current <= WARM_WINDOW_MS;
      const delay = warm ? WARM_DELAY_MS : HOVER_DELAY_MS;
      timerRef.current = setTimeout(() => {
        timerRef.current = null;
        if (hoveredRef.current !== target || !target.isConnected) return;
        const fresh = readElementTooltip(target);
        if (!fresh) {
          closeTip();
          return;
        }
        visibleRef.current = true;
        setTip({ anchor: target, text: fresh });
      }, delay);
    };

    const onPointerOut = (e: PointerEvent) => {
      const current = hoveredRef.current;
      if (!current || e.pointerType !== 'mouse') return;
      const next = e.relatedTarget instanceof Node ? e.relatedTarget : null;
      if (next && (current.contains(next) || bubbleRef.current?.contains(next))) return;
      if (next && !findTooltipTarget(next) && inGap(e)) {
        document.addEventListener('pointermove', trackGap);
        return;
      }
      releaseHover();
    };

    const onPointerDown = () => {
      releaseHover();
    };

    const onFocusIn = (e: FocusEvent) => {
      if (!canHover()) return;
      const target = findTooltipTarget(e.target);
      if (!target || !target.matches(':focus-visible')) return;
      const text = readElementTooltip(target);
      if (!text) return;
      focusedRef.current = target;
      watchAnchor(target);
      visibleRef.current = true;
      setTip({ anchor: target, text });
    };

    const onFocusOut = (e: FocusEvent) => {
      const current = focusedRef.current;
      if (!current) return;
      const next = e.relatedTarget instanceof Node ? e.relatedTarget : null;
      if (next && current.contains(next)) return;
      focusedRef.current = null;
      if (!hoveredRef.current) {
        disconnectObserver();
        closeTip();
      }
    };

    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') releaseHover();
    };

    const onViewportShift = () => {
      if (visibleRef.current || timerRef.current !== null) releaseHover();
    };

    document.addEventListener('pointerover', onPointerOver);
    document.addEventListener('pointerout', onPointerOut);
    document.addEventListener('pointerdown', onPointerDown, true);
    document.addEventListener('focusin', onFocusIn);
    document.addEventListener('focusout', onFocusOut);
    document.addEventListener('keydown', onKeyDown, true);
    window.addEventListener('scroll', onViewportShift, true);
    window.addEventListener('resize', onViewportShift);
    window.addEventListener('blur', onViewportShift);

    return () => {
      releaseHover();
      document.removeEventListener('pointerover', onPointerOver);
      document.removeEventListener('pointerout', onPointerOut);
      document.removeEventListener('pointerdown', onPointerDown, true);
      document.removeEventListener('focusin', onFocusIn);
      document.removeEventListener('focusout', onFocusOut);
      document.removeEventListener('keydown', onKeyDown, true);
      window.removeEventListener('scroll', onViewportShift, true);
      window.removeEventListener('resize', onViewportShift);
      window.removeEventListener('blur', onViewportShift);
    };
  }, []);

  useLayoutEffect(() => {
    if (!tip) {
      setStyle(HIDDEN_STYLE);
      return;
    }
    if (!tip.anchor.isConnected) {
      visibleRef.current = false;
      setTip(null);
      return;
    }
    const bubble = bubbleRef.current;
    if (!bubble) return;
    const rect = tip.anchor.getBoundingClientRect();
    if (rect.width === 0 && rect.height === 0) {
      setStyle(HIDDEN_STYLE);
      return;
    }
    const pos = computeTooltipPosition(
      rect,
      { width: bubble.offsetWidth, height: bubble.offsetHeight },
      { width: window.innerWidth, height: window.innerHeight },
      preferredTooltipPlacement(tip.anchor),
      resolveTooltipContainerBounds(tip.anchor),
    );
    setPlacement(pos.placement);
    setStyle({ left: pos.left, top: pos.top, visibility: 'visible' });
  }, [tip]);

  if (!tip || typeof document === 'undefined') return null;

  return createPortal(
    <div
      ref={bubbleRef}
      id="wb-icon-tooltip"
      data-testid="wb-icon-tooltip"
      data-placement={placement}
      className="icon-tooltip"
      role="tooltip"
      style={style}
    >
      {tip.text}
    </div>,
    document.body,
  );
}
