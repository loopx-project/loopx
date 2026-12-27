import assert from 'node:assert/strict';
import { test } from 'node:test';
import {
  computeTooltipPosition,
  ICON_TOOLTIP_SELECTOR,
  isPopupExpanded,
  preferredTooltipPlacement,
  resolveTooltipText,
} from '../src/icon-tooltip.js';

test('resolveTooltipText prioritizes explicit hints and suppresses open popup triggers without hiding rail collapse', () => {
  assert.equal(
    resolveTooltipText({
      dataTooltip: 'Custom hint',
      stashedTitle: 'Stashed title',
      title: 'Live title',
      ariaLabel: 'Accessible label',
    }),
    'Custom hint',
  );
  assert.equal(
    resolveTooltipText({
      stashedTitle: 'Stashed title',
      title: '',
      ariaLabel: 'Accessible label',
    }),
    'Stashed title',
  );
  assert.equal(
    resolveTooltipText({
      ariaLabel: '  关闭搜索  ',
    }),
    '关闭搜索',
  );
  assert.equal(resolveTooltipText({ title: '   ', ariaLabel: '' }), null);

  // Open menu trigger suppresses its tooltip so it never overlaps the floating menu.
  assert.equal(isPopupExpanded({ ariaHaspopup: 'menu', ariaExpanded: 'true' }), true);
  assert.equal(
    resolveTooltipText({
      title: '新建 loop 或普通对话',
      ariaLabel: '新建',
      ariaHaspopup: 'menu',
      ariaExpanded: 'true',
    }),
    null,
  );

  // Non-popup expand/collapse toggles (like LoopRightRail's collapse chevron) still show their tooltip.
  assert.equal(isPopupExpanded({ ariaExpanded: 'true' }), false);
  assert.equal(
    resolveTooltipText({
      title: '收起工具栏',
      ariaLabel: '收起工具栏',
      ariaExpanded: 'true',
    }),
    '收起工具栏',
  );
});

test('preferredTooltipPlacement picks left for right rail, top for footer/composer, and bottom for top bars', () => {
  const mockIn = (matchedSelector: string | null) => ({
    closest(selector: string) {
      if (!matchedSelector) return null;
      return selector.split(',').some((s) => s.trim() === matchedSelector) ? ({} as Element) : null;
    },
  });

  assert.equal(preferredTooltipPlacement(mockIn('.wb-right-rail')), 'left');
  assert.equal(preferredTooltipPlacement(mockIn('.sidebar-float')), 'top');
  assert.equal(preferredTooltipPlacement(mockIn('.composer')), 'top');
  assert.equal(preferredTooltipPlacement(mockIn(null)), 'bottom');
  assert.match(ICON_TOOLTIP_SELECTOR, /button\.round-btn/);
  assert.match(ICON_TOOLTIP_SELECTOR, /button\.wb-rail-btn/);
  assert.match(ICON_TOOLTIP_SELECTOR, /button\.icon-btn:not\(\.topbar-plan\)/);
});

test('computeTooltipPosition centers on the anchor, clamps to viewport edges, and flips above when needed', () => {
  const viewport = { width: 1280, height: 800 };

  // Sidebar top-bar bell button -> centered below.
  const bellPos = computeTooltipPosition(
    { left: 150, top: 14, right: 182, bottom: 46, width: 32, height: 32 },
    { width: 220, height: 28 },
    viewport,
    'bottom',
  );
  assert.deepEqual(bellPos, { left: 56, top: 53, placement: 'bottom' });

  // Near left viewport edge -> clamped at 8px margin.
  const edgePos = computeTooltipPosition(
    { left: 10, top: 14, right: 42, bottom: 46, width: 32, height: 32 },
    { width: 180, height: 28 },
    viewport,
    'bottom',
  );
  assert.equal(edgePos.left, 8);
  assert.equal(edgePos.placement, 'bottom');

  // Right-rail tool button -> placed to the left of the rail, vertically centered.
  const railPos = computeTooltipPosition(
    { left: 1244, top: 200, right: 1272, bottom: 228, width: 28, height: 28 },
    { width: 84, height: 26 },
    viewport,
    'left',
  );
  assert.deepEqual(railPos, { left: 1153, top: 201, placement: 'left' });

  // Sidebar bottom settings button -> placed above.
  const footPos = computeTooltipPosition(
    { left: 16, top: 752, right: 48, bottom: 784, width: 32, height: 32 },
    { width: 60, height: 26 },
    viewport,
    'top',
  );
  assert.deepEqual(footPos, { left: 8, top: 719, placement: 'top' });

  // Sidebar top-right icon button -> stays inside the 288px sidebar column instead of crossing the divider.
  const inSidebarPos = computeTooltipPosition(
    { left: 244, top: 14, right: 276, bottom: 46, width: 32, height: 32 },
    { width: 236, height: 28 },
    viewport,
    'bottom',
    { left: 0, right: 288 },
  );
  assert.equal(inSidebarPos.left + 236 <= 280, true);
  assert.equal(inSidebarPos.left >= 8, true);
});
