import assert from 'node:assert/strict';
import { existsSync, readFileSync } from 'node:fs';
import { test } from 'node:test';

const publicDir = new URL('../public/', import.meta.url);
const canonical = readFileSync(new URL('../../../../../docs/assets/loopx-logo.svg', import.meta.url), 'utf8');
const orbit = /<path d="([^"]+)"/.exec(canonical)![1];
const nodes = [...canonical.matchAll(/<circle cx="([^"]+)" cy="([^"]+)" r="([^"]+)"/g)].map(m => m.slice(1));

test('Workbench SVG brand assets share the canonical orbit and three nodes in every theme', () => {
  for (const file of ['../public/favicon.svg', '../src/assets/loo-icon-blue.svg', '../src/assets/loo-icon-dark.svg', '../src/assets/loo-icon-paper.svg']) {
    const svg = readFileSync(new URL(file, import.meta.url), 'utf8');
    const paths = [...svg.matchAll(/<path d="([^"]+)"/g)].map(m => m[1]);
    assert.ok(paths.length > 0, file);
    for (const path of paths) assert.equal(path, orbit, file);
    const actualNodes = [...svg.matchAll(/<circle cx="([^"]+)" cy="([^"]+)" r="([^"]+)"/g)].map(m => m.slice(1));
    assert.deepEqual(actualNodes, paths.flatMap(() => nodes), file);
    assert.match(svg, /viewBox="0 0 800 800"/);
  }
  const favicon = readFileSync(new URL('favicon.svg', publicDir), 'utf8');
  assert.match(favicon, /prefers-color-scheme: dark/);
  for (const color of ['#38bdf8', '#6366f1', '#8b5cf6']) assert.ok(favicon.includes(color));
});

test('Workbench raster brand assets retain their advertised PNG sizes and opaque iOS format', () => {
  for (const [file, size] of [['favicon-32.png', 32], ['apple-touch-icon.png', 180], ['pwa/icon-192.png', 192], ['pwa/icon-512.png', 512], ['loopx-icon.png', 1024]] as const) {
    const png = readFileSync(new URL(file, publicDir));
    assert.equal(png.subarray(0, 8).toString('hex'), '89504e470d0a1a0a', file);
    assert.equal(png.readUInt32BE(16), size, file);
    assert.equal(png.readUInt32BE(20), size, file);
    if (file === 'apple-touch-icon.png') assert.equal(png[25], 2, 'iOS uses opaque RGB, not RGBA');
  }
  assert.equal(existsSync(new URL('loochat-icon.png', publicDir)), false);
});

test('every browser and install icon reference uses the current cache key and an existing asset', () => {
  const html = readFileSync(new URL('../index.html', import.meta.url), 'utf8');
  for (const file of ['favicon-32.png', 'favicon.svg', 'apple-touch-icon.png']) assert.ok(html.includes(`/${file}?v=loopx-4`));
  const manifest = JSON.parse(readFileSync(new URL('manifest.webmanifest', publicDir), 'utf8'));
  assert.deepEqual(manifest.icons.map((icon: { src: string }) => icon.src), [
    '/pwa/icon-192.png?v=loopx-4', '/pwa/icon-512.png?v=loopx-4', '/loopx-icon.png?v=loopx-4',
  ]);
  for (const icon of manifest.icons) assert.ok(existsSync(new URL(icon.src.split('?')[0].slice(1), publicDir)));
});
