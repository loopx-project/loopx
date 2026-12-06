import { test } from 'node:test';
import assert from 'node:assert/strict';
import { findPathRefs, splitAtRefs, uniquePaths } from '../src/path-refs.js';

const found = (text: string) => findPathRefs(text).map(ref => [text.slice(ref.start, ref.end), ref.path, ref.text, ref.line ?? null]);

test('the paths a message names: absolute, home, or relative with a folder and an extension, behind a `file:` label, with a line, in any script', () => {
  // The report that started this: three pictures, each behind a `file:` label, across soft line breaks.
  const shot = '图标做好了：\nfile: /home/me/proj/icons.png file:\n/srv/me/site/favicon.svg file:\n/srv/me/loochat-icon.png\n拿去。';
  assert.deepEqual(found(shot), [
    ['file: /home/me/proj/icons.png', '/home/me/proj/icons.png', '/home/me/proj/icons.png', null],
    ['file:\n/srv/me/site/favicon.svg', '/srv/me/site/favicon.svg', '/srv/me/site/favicon.svg', null],
    ['file:\n/srv/me/loochat-icon.png', '/srv/me/loochat-icon.png', '/srv/me/loochat-icon.png', null],
  ]);
  // The URL forms of the label; an address has its escapes read, and is shown as written.
  assert.deepEqual(found('file:///home/me/a%20b.png, file:/home/me/c.png，file:d/e.png'), [
    ['file:///home/me/a%20b.png', '/home/me/a b.png', '/home/me/a%20b.png', null],
    ['file:/home/me/c.png', '/home/me/c.png', '/home/me/c.png', null],
    ['file:d/e.png', 'd/e.png', 'd/e.png', null],
  ]);
  assert.deepEqual(found('报告在 /tmp/out/report.md. 改了 src/a.ts:12 和 packages/web/src/App.tsx:120:5，见 ~/notes/plan.md 与 /etc/hosts，还有 packages/web/src/path-refs.ts#L10-20 和 a/b/c.txt'), [
    ['/tmp/out/report.md', '/tmp/out/report.md', '/tmp/out/report.md', null],
    ['src/a.ts:12', 'src/a.ts', 'src/a.ts:12', 12],
    ['packages/web/src/App.tsx:120:5', 'packages/web/src/App.tsx', 'packages/web/src/App.tsx:120:5', 120],
    ['~/notes/plan.md', '~/notes/plan.md', '~/notes/plan.md', null],
    ['/etc/hosts', '/etc/hosts', '/etc/hosts', null],
    ['packages/web/src/path-refs.ts#L10-20', 'packages/web/src/path-refs.ts', 'packages/web/src/path-refs.ts#L10-20', 10],
    ['a/b/c.txt', 'a/b/c.txt', 'a/b/c.txt', null],
  ]);
  // Names in any script; a Chinese word right after an extension is not part of the path.
  assert.deepEqual(found('图在 /srv/home/me/图标/截图.png，拿去'), [['/srv/home/me/图标/截图.png', '/srv/home/me/图标/截图.png', '/srv/home/me/图标/截图.png', null]]);
});

test('what is not a path stays words: one folder, a version, a web address, a label that is part of a word', () => {
  assert.deepEqual(found('不是 /tmp，不是 deepseek/v4.1，不是 https://x.io/a/b.ts，不是 v1.2、e.g.、i.e.、12/03、foo.DOMPurify'), []);
  // A label glued to a word is no label: the path after it is found on its own.
  assert.deepEqual(found('见myfile: /tmp/r.png'), [['/tmp/r.png', '/tmp/r.png', '/tmp/r.png', null]]);
});

test('each path once for asking, and a text cut at the paths that are there', () => {
  const text = 'x /a/x.ts /a/x.ts y /b/y.ts:3 z /c/z.md';
  const refs = findPathRefs(text);
  assert.deepEqual(uniquePaths(refs), ['/a/x.ts', '/b/y.ts', '/c/z.md']);
  const there = new Set(['/b/y.ts']);
  const parts = splitAtRefs(text, refs, ref => there.has(ref.path));
  assert.deepEqual(parts, ['x /a/x.ts /a/x.ts y ', refs[2]!, ' z /c/z.md']);
});
