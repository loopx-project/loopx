import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { APPEARANCE_KEY, DEFAULT_APPEARANCE, PALETTES, parseAppearance, resolveTheme } from '../src/appearance.js';

test('nothing saved, or something unreadable, gives the defaults', () => {
  assert.deepEqual(parseAppearance(null), DEFAULT_APPEARANCE);
  assert.deepEqual(parseAppearance('not json'), DEFAULT_APPEARANCE);
  assert.deepEqual(parseAppearance('"dark"'), DEFAULT_APPEARANCE);
  assert.deepEqual(parseAppearance('null'), DEFAULT_APPEARANCE);
});

test('a saved choice is read back', () => {
  assert.deepEqual(parseAppearance('{"mode":"dark","palette":"nord"}'), { mode: 'dark', palette: 'nord' });
});

test('each half falls back on its own', () => {
  // A palette from a newer build must not cost the user their light-or-dark choice, and the other way round.
  assert.deepEqual(parseAppearance('{"mode":"light","palette":"gone"}'), { mode: 'light', palette: 'codex' });
  assert.deepEqual(parseAppearance('{"mode":"dim","palette":"gruvbox"}'), { mode: 'system', palette: 'gruvbox' });
  assert.deepEqual(parseAppearance('{"mode":1,"palette":["nord"]}'), DEFAULT_APPEARANCE);
});

test('"follow the system" resolves against the system, a fixed mode does not', () => {
  assert.equal(resolveTheme('system', true), 'dark');
  assert.equal(resolveTheme('system', false), 'light');
  assert.equal(resolveTheme('light', true), 'light');
  assert.equal(resolveTheme('dark', false), 'dark');
});

test('every palette on offer has its colours in the stylesheet, light and dark', () => {
  const css = readFileSync(new URL('../src/styles.css', import.meta.url), 'utf8');
  for (const { id } of PALETTES) {
    assert.ok(css.includes(`[data-palette='${id}']`), `${id} has no light colours`);
    assert.ok(css.includes(`[data-palette='${id}'][data-theme='dark']`), `${id} has no dark colours`);
  }
  // And the stylesheet has none the panel does not offer.
  const styled = new Set([...css.matchAll(/\[data-palette='([a-z-]+)'\]/g)].map((m) => m[1]));
  assert.deepEqual([...styled].sort(), PALETTES.map((p) => p.id).sort());
});

test('index.html loads external bootstrap.js (no inline script) which reads the same storage key before first paint', () => {
  const html = readFileSync(new URL('../index.html', import.meta.url), 'utf8');
  assert.ok(html.includes('<script src="/bootstrap.js"></script>'));
  // Every <script> in index.html must be external so strict `script-src 'self'` CSP holds.
  assert.doesNotMatch(html, /<script(?![^>]*\bsrc=)[^>]*>/i);
  const bootstrap = readFileSync(new URL('../public/bootstrap.js', import.meta.url), 'utf8');
  assert.ok(bootstrap.includes(`localStorage.getItem('${APPEARANCE_KEY}')`));
});

test('default light root uses neutral white codex tokens while explicit paper retains warm paper tones', () => {
  const css = readFileSync(new URL('../src/styles.css', import.meta.url), 'utf8');
  const rootMatch = css.match(/:root,\s*\[data-palette='paper'\]\s*\{([\s\S]*?)\n\}/);
  assert.ok(rootMatch, ':root base token block exists');
  assert.match(rootMatch[1], /--bg:\s*#ffffff;/);
  assert.match(rootMatch[1], /--sidebar:\s*#f5f4f7;/);
  assert.match(rootMatch[1], /--surface:\s*#ffffff;/);
  assert.match(rootMatch[1], /--surface-2:\s*#f9f9fb;/);
  assert.doesNotMatch(rootMatch[1], /#f8f6f1|#f1efe9/);

  const paperMatch = css.match(/\}\n+\[data-palette='paper'\]\s*\{([\s\S]*?)\n\}/);
  assert.ok(paperMatch, 'explicit [data-palette="paper"] light override exists');
  assert.match(paperMatch[1], /--bg:\s*#f8f6f1;/);
  assert.match(paperMatch[1], /--sidebar:\s*#f1efe9;/);
  assert.match(paperMatch[1], /--surface-2:\s*#fbfaf7;/);
  assert.match(paperMatch[1], /--text:\s*#1f1e1c;/);
});

test('showcase mode defaults to DEFAULT_APPEARANCE.palette instead of paper', () => {
  const app = readFileSync(new URL('../src/App.tsx', import.meta.url), 'utf8');
  assert.match(app, /useAppearance\(\s*showcase \? 'calli\.showcase\.appearance' : undefined,\s*showcase \? \{ mode: showcase\.theme, palette: DEFAULT_APPEARANCE\.palette \} : undefined\s*\)/);
  assert.doesNotMatch(app, /showcase \? \{ mode: showcase\.theme, palette: 'paper' \}/);
});

test('narrow light surface keeps pure white sidebar for both codex and unset data-palette', () => {
  const surface = readFileSync(new URL('../src/workbench-surface.css', import.meta.url), 'utf8');
  assert.match(
    surface,
    /@media \(max-width: 899\.98px\)\s*\{\s*:root\[data-palette='codex'\]:not\(\[data-theme='dark'\]\),\s*:root:not\(\[data-palette\]\):not\(\[data-theme='dark'\]\)\s*\{[^}]*--sidebar:\s*#ffffff;[^}]*--below:\s*#ffffff;/,
  );
  assert.match(
    surface,
    /@media \(prefers-color-scheme: dark\)\s*\{[\s\S]*?:root:not\(\[data-palette\]\):not\(\[data-theme\]\)\s*\{[^}]*--sidebar:\s*#161514;/,
  );
});
