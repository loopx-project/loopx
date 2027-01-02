/**
 * Reusable UI RSI mechanical verification helpers for isolated Playwright runs:
 * dual viewport (390x844 phone + 1280x900 desktop) x dual theme (light + dark) x
 * state transitions with zero horizontal jump, zero root/ancestor/viewport clipping,
 * zero sibling overlap, and zero console.error / pageerror regressions.
 *
 * Run via `npm run test:rsi-gate -w @calli/e2e` (after building daemon + web);
 * `npm run test:e2e` discovers `test/ui-rsi-gate.spec.mjs` automatically and
 * `npm run test:runner -w @calli/e2e` runs the pure-function tests in `ui-rsi-gate.test.mjs`.
 */
import assert from 'node:assert/strict';

export const RSI_MATRIX = Object.freeze([
  Object.freeze({ name: 'phone-light', width: 390, height: 844, mobile: true, colorScheme: 'light' }),
  Object.freeze({ name: 'phone-dark', width: 390, height: 844, mobile: true, colorScheme: 'dark' }),
  Object.freeze({ name: 'desktop-light', width: 1280, height: 900, mobile: false, colorScheme: 'light' }),
  Object.freeze({ name: 'desktop-dark', width: 1280, height: 900, mobile: false, colorScheme: 'dark' }),
]);

/** Pure viewport and clipping-ancestor containment check over measured element rects. */
export function findViewportViolations(viewport, boxes, tolerancePx = 1) {
  const violations = [];
  if (!viewport || !Number.isFinite(viewport.width) || !Number.isFinite(viewport.height) || viewport.width <= 0 || viewport.height <= 0) {
    return ['viewport: invalid non-finite or non-positive dimensions'];
  }
  for (const box of boxes) {
    if (box.missing) {
      if (box.required) violations.push(`${box.label}: missing required control`);
      continue;
    }
    if (box.styleHidden) {
      if (box.required) violations.push(`${box.label}: hidden by computed style (visibility/opacity/display)`);
      continue;
    }
    const coords = [box.left, box.right, box.top, box.bottom, box.width, box.height];
    if (!coords.every(Number.isFinite)) {
      violations.push(`${box.label}: non-finite bounding box`);
      continue;
    }
    if (box.width <= 0 || box.height <= 0) {
      if (box.required) violations.push(`${box.label}: zero-sized required control`);
      continue;
    }
    if (box.left < -tolerancePx) {
      violations.push(`${box.label}: left=${box.left.toFixed(1)} clips past viewport left`);
    }
    if (box.right > viewport.width + tolerancePx) {
      violations.push(`${box.label}: right=${box.right.toFixed(1)} exceeds viewport width ${viewport.width}`);
    }
    if (box.top < -tolerancePx) {
      violations.push(`${box.label}: top=${box.top.toFixed(1)} clips past viewport top`);
    }
    if (box.bottom > viewport.height + tolerancePx) {
      violations.push(`${box.label}: bottom=${box.bottom.toFixed(1)} exceeds viewport height ${viewport.height}`);
    }
    for (const clip of box.clipBounds ?? []) {
      if (clip.clipX) {
        if (box.left < clip.left - tolerancePx) {
          violations.push(`${box.label}: left=${box.left.toFixed(1)} clipped by ancestor ${clip.label} left=${clip.left.toFixed(1)}`);
        }
        if (box.right > clip.right + tolerancePx) {
          violations.push(`${box.label}: right=${box.right.toFixed(1)} clipped by ancestor ${clip.label} right=${clip.right.toFixed(1)}`);
        }
      }
      if (clip.clipY) {
        if (box.top < clip.top - tolerancePx) {
          violations.push(`${box.label}: top=${box.top.toFixed(1)} clipped by ancestor ${clip.label} top=${clip.top.toFixed(1)}`);
        }
        if (box.bottom > clip.bottom + tolerancePx) {
          violations.push(`${box.label}: bottom=${box.bottom.toFixed(1)} clipped by ancestor ${clip.label} bottom=${clip.bottom.toFixed(1)}`);
        }
      }
    }
  }
  return violations;
}

/** Pure pairwise overlap detector for controls that must remain independently clickable. */
export function findControlOverlaps(boxes, tolerancePx = 1) {
  const overlaps = [];
  const visible = boxes.filter(
    (box) => !box.missing && !box.styleHidden && Number.isFinite(box.left) && box.width > 0 && box.height > 0,
  );
  for (let i = 0; i < visible.length; i++) {
    for (let j = i + 1; j < visible.length; j++) {
      const a = visible[i];
      const b = visible[j];
      const overlapX = Math.min(a.right, b.right) - Math.max(a.left, b.left);
      const overlapY = Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top);
      if (overlapX > tolerancePx && overlapY > tolerancePx) {
        overlaps.push(`${a.label} overlaps ${b.label} (${overlapX.toFixed(1)}x${overlapY.toFixed(1)}px)`);
      }
    }
  }
  return overlaps;
}

/** Pure horizontal-jump evaluator (dx <= tolerancePx). */
export function measureHorizontalJump(before, after, tolerancePx = 1) {
  assert.ok(before && Number.isFinite(before.x), 'before bounding box with finite numeric x is required');
  assert.ok(after && Number.isFinite(after.x), 'after bounding box with finite numeric x is required');
  const dx = Math.abs(after.x - before.x);
  return { dx, ok: dx <= tolerancePx };
}

/** Pure check that a scrolled menu's final item is visible, non-degenerate, and unclipped by menu or viewport. */
export function checkScrollableMenuLastItem(menuBox, lastItemBox, viewportHeight, tolerancePx = 1, meta = {}) {
  if (!menuBox) return { ok: false, reason: 'menu bounding box is missing' };
  if (!lastItemBox) return { ok: false, reason: 'last menu item bounding box is missing' };
  if (!Number.isFinite(viewportHeight) || viewportHeight <= 0) {
    return { ok: false, reason: 'viewportHeight must be a positive finite number' };
  }
  if (meta.expectedLastText && (!meta.actualLastText || !meta.actualLastText.includes(meta.expectedLastText))) {
    return {
      ok: false,
      reason: `expected final item containing "${meta.expectedLastText}", got "${meta.actualLastText ?? ''}"`,
    };
  }
  if (meta.styleVisible === false) {
    return { ok: false, reason: 'last menu item is hidden by computed style (display/visibility/opacity)' };
  }
  if (meta.reachedBottom === false) {
    return { ok: false, reason: 'menu scroll container did not reach its bottom' };
  }
  if (![menuBox.top, menuBox.bottom].every(Number.isFinite) || menuBox.bottom <= menuBox.top) {
    return { ok: false, reason: 'menu bounding box is degenerate or non-finite' };
  }
  if (![lastItemBox.top, lastItemBox.bottom].every(Number.isFinite) || lastItemBox.bottom <= lastItemBox.top) {
    return { ok: false, reason: 'last menu item bounding box is degenerate or non-finite' };
  }
  if (
    lastItemBox.left !== undefined && lastItemBox.right !== undefined
    && (![lastItemBox.left, lastItemBox.right].every(Number.isFinite) || lastItemBox.right <= lastItemBox.left)
  ) {
    return { ok: false, reason: 'last menu item has zero or non-finite width' };
  }
  if (lastItemBox.bottom > menuBox.bottom + tolerancePx) {
    return {
      ok: false,
      reason: `last item bottom=${lastItemBox.bottom.toFixed(1)} clipped by menu bottom=${menuBox.bottom.toFixed(1)}`,
    };
  }
  if (lastItemBox.bottom > viewportHeight + tolerancePx) {
    return {
      ok: false,
      reason: `last item bottom=${lastItemBox.bottom.toFixed(1)} clipped by viewport height=${viewportHeight}`,
    };
  }
  if (lastItemBox.top < -tolerancePx) {
    return {
      ok: false,
      reason: `last item top=${lastItemBox.top.toFixed(1)} clips above viewport top`,
    };
  }
  if (lastItemBox.top < menuBox.top - tolerancePx) {
    return {
      ok: false,
      reason: `last item top=${lastItemBox.top.toFixed(1)} above menu top=${menuBox.top.toFixed(1)}`,
    };
  }
  if (
    menuBox.left !== undefined && menuBox.right !== undefined
    && lastItemBox.left !== undefined && lastItemBox.right !== undefined
  ) {
    if (lastItemBox.left < menuBox.left - tolerancePx || lastItemBox.right > menuBox.right + tolerancePx) {
      return {
        ok: false,
        reason: `last item [${lastItemBox.left.toFixed(1)}, ${lastItemBox.right.toFixed(1)}] clipped horizontally by menu [${menuBox.left.toFixed(1)}, ${menuBox.right.toFixed(1)}]`,
      };
    }
  }
  return { ok: true, reason: '' };
}

/** Pure runtime error collector for pageerror and console.error messages. */
export function createRuntimeErrorCollector({ ignoreConsolePatterns = [] } = {}) {
  const entries = [];
  const normalizedPatterns = ignoreConsolePatterns.map((pattern) =>
    pattern instanceof RegExp
      ? new RegExp(pattern.source, pattern.flags.replace(/[gy]/g, ''))
      : String(pattern),
  );
  const shouldIgnore = (text) => normalizedPatterns.some((pattern) =>
    pattern instanceof RegExp ? pattern.test(text) : text.includes(pattern),
  );
  return {
    recordPageError(message) {
      entries.push(`pageerror: ${message}`);
    },
    recordConsoleError(text) {
      if (!shouldIgnore(text)) entries.push(`console.error: ${text}`);
    },
    errors() {
      return [...entries];
    },
    assertClean(label = 'page') {
      assert.deepEqual(entries, [], `${label}: unexpected runtime errors`);
    },
  };
}

/** Attach pageerror + console.error guard to a Playwright page, returning a detachable collector. */
export function attachRuntimeErrorGuard(page, options = {}) {
  const collector = createRuntimeErrorCollector(options);
  const onPageError = (error) => collector.recordPageError(error.message);
  const onConsole = (message) => {
    if (message.type() === 'error') collector.recordConsoleError(message.text());
  };
  page.on('pageerror', onPageError);
  page.on('console', onConsole);
  return {
    ...collector,
    detach() {
      page.off('pageerror', onPageError);
      page.off('console', onConsole);
    },
  };
}

/** Assert document root has zero horizontal overflow. */
export async function assertNoHorizontalOverflow(page, label, tolerancePx = 1) {
  const metrics = await page.evaluate(() => ({
    scrollWidth: document.documentElement.scrollWidth,
    innerWidth: window.innerWidth,
  }));
  assert.ok(
    metrics.scrollWidth <= metrics.innerWidth + tolerancePx,
    `${label}: horizontal overflow scrollWidth=${metrics.scrollWidth} > innerWidth=${metrics.innerWidth}`,
  );
}

/** Assert all specified selectors stay inside the viewport and every clipping ancestor without overlapping. */
export async function assertControlsInViewport(
  page,
  targets,
  label,
  tolerancePx = 1,
  { checkOverlap = false } = {},
) {
  const normalized = targets.map((target) =>
    typeof target === 'string' ? { selector: target, label: target, required: true } : { required: true, ...target },
  );
  const { viewport, boxes } = await page.evaluate((items) => {
    const isClipping = (val) => val === 'hidden' || val === 'clip' || val === 'scroll' || val === 'auto';
    const isElementStyleVisible = (node) => {
      if (typeof node.checkVisibility === 'function'
        && !node.checkVisibility({ opacityProperty: true, visibilityProperty: true })) {
        return false;
      }
      const own = getComputedStyle(node);
      if (
        own.display === 'none'
        || own.visibility === 'hidden'
        || own.visibility === 'collapse'
        || Number.parseFloat(own.opacity) <= 0
      ) {
        return false;
      }
      for (let cur = node.parentElement ?? null; cur; cur = cur.parentElement ?? null) {
        const cs = getComputedStyle(cur);
        if (cs.display === 'none' || Number.parseFloat(cs.opacity) <= 0) {
          return false;
        }
      }
      return true;
    };
    return {
      viewport: { width: window.innerWidth, height: window.innerHeight },
      boxes: items.map(({ selector, label: itemLabel, required }) => {
        const el = document.querySelector(selector);
        if (!el) return { label: itemLabel, required, missing: true };
        const styleHidden = !isElementStyleVisible(el);
        const r = el.getBoundingClientRect();
        const clipBounds = [];
        let ancestor = el.parentElement;
        while (ancestor && ancestor !== document.documentElement && ancestor !== document.body) {
          const cs = getComputedStyle(ancestor);
          const clipX = isClipping(cs.overflowX);
          const clipY = isClipping(cs.overflowY);
          if (clipX || clipY) {
            const ar = ancestor.getBoundingClientRect();
            const ancLabel = ancestor.className && typeof ancestor.className === 'string'
              ? `.${ancestor.className.trim().split(/\s+/)[0]}`
              : ancestor.tagName.toLowerCase();
            clipBounds.push({
              label: ancLabel,
              clipX,
              clipY,
              left: ar.left,
              right: ar.right,
              top: ar.top,
              bottom: ar.bottom,
            });
          }
          ancestor = ancestor.parentElement;
        }
        return {
          label: itemLabel,
          required,
          missing: false,
          styleHidden,
          left: r.left,
          right: r.right,
          top: r.top,
          bottom: r.bottom,
          width: r.width,
          height: r.height,
          clipBounds,
        };
      }),
    };
  }, normalized);
  const violations = findViewportViolations(viewport, boxes, tolerancePx);
  assert.deepEqual(violations, [], `${label}: viewport/ancestor clipping violations`);
  if (checkOverlap) {
    const overlaps = findControlOverlaps(boxes, tolerancePx);
    assert.deepEqual(overlaps, [], `${label}: overlapping controls`);
  }
}

/** Measure each target selector's x coordinate before and after `action()`, asserting zero horizontal jump. */
export async function assertZeroHorizontalJump(page, selectors, action, label, tolerancePx = 1) {
  const measure = async () => page.evaluate((list) => list.map((selector) => {
    const el = document.querySelector(selector);
    if (!el) return { selector, box: null };
    const r = el.getBoundingClientRect();
    return { selector, box: { x: r.x, width: r.width, height: r.height } };
  }), selectors);

  const before = await measure();
  await action();
  const after = await measure();

  for (let i = 0; i < selectors.length; i++) {
    const sel = selectors[i];
    assert.ok(before[i].box && before[i].box.width > 0 && before[i].box.height > 0, `${label}: ${sel} not visible before action`);
    assert.ok(after[i].box && after[i].box.width > 0 && after[i].box.height > 0, `${label}: ${sel} not visible after action`);
    const result = measureHorizontalJump(before[i].box, after[i].box, tolerancePx);
    assert.equal(
      result.ok,
      true,
      `${label}: ${sel} jumped horizontally by ${result.dx.toFixed(2)}px (tolerance ${tolerancePx}px)`,
    );
  }
}

/**
 * Scroll a menu container to the bottom and verify its actual final item (never skipping hidden/zero-size
 * items) is visible, matches `expectedLastText` when given, and is unclipped by the menu and viewport.
 */
export async function assertScrollableMenuLastItemVisible(
  page,
  menuSelector,
  itemSelector,
  label,
  { tolerancePx = 1, expectScrollable = true, expectedLastText = null } = {},
) {
  const result = await page.evaluate(({ menuSel, itemSel }) => {
    const menu = document.querySelector(menuSel);
    if (!menu) {
      return {
        menuBox: null,
        lastItemBox: null,
        viewportHeight: window.innerHeight,
        scrollable: false,
        reachedBottom: false,
        styleVisible: false,
        actualLastText: '',
      };
    }
    const scrollable = menu.scrollHeight > menu.clientHeight;
    menu.scrollTop = menu.scrollHeight;
    const reachedBottom = !scrollable || (menu.scrollTop + menu.clientHeight >= menu.scrollHeight - 2);
    // Always pin the actual final DOM option without filtering zero-size/hidden items or searching earlier items by text.
    const items = [...menu.querySelectorAll(itemSel)];
    const last = items.at(-1);
    const m = menu.getBoundingClientRect();
    if (!last) {
      return {
        menuBox: { left: m.left, right: m.right, top: m.top, bottom: m.bottom },
        lastItemBox: null,
        viewportHeight: window.innerHeight,
        scrollable,
        reachedBottom,
        styleVisible: false,
        actualLastText: '',
      };
    }
    const isElementStyleVisible = (node) => {
      if (typeof node.checkVisibility === 'function'
        && !node.checkVisibility({ opacityProperty: true, visibilityProperty: true })) {
        return false;
      }
      const own = getComputedStyle(node);
      if (
        own.display === 'none'
        || own.visibility === 'hidden'
        || own.visibility === 'collapse'
        || Number.parseFloat(own.opacity) <= 0
      ) {
        return false;
      }
      for (let cur = node.parentElement ?? null; cur; cur = cur.parentElement ?? null) {
        const cs = getComputedStyle(cur);
        if (cs.display === 'none' || Number.parseFloat(cs.opacity) <= 0) {
          return false;
        }
      }
      return true;
    };
    const styleVisible = isElementStyleVisible(last);
    const l = last.getBoundingClientRect();
    return {
      menuBox: { left: m.left, right: m.right, top: m.top, bottom: m.bottom },
      lastItemBox: { left: l.left, right: l.right, top: l.top, bottom: l.bottom },
      viewportHeight: window.innerHeight,
      scrollable,
      reachedBottom,
      styleVisible,
      actualLastText: (last.textContent ?? '').trim(),
    };
  }, { menuSel: menuSelector, itemSel: itemSelector });

  if (expectScrollable) {
    assert.equal(result.scrollable, true, `${label}: ${menuSelector} did not overflow vertically to test scrolling`);
  }
  const check = checkScrollableMenuLastItem(
    result.menuBox,
    result.lastItemBox,
    result.viewportHeight,
    tolerancePx,
    {
      expectedLastText,
      actualLastText: result.actualLastText,
      styleVisible: result.styleVisible,
      reachedBottom: result.reachedBottom,
    },
  );
  assert.equal(check.ok, true, `${label}: ${check.reason}`);
}
