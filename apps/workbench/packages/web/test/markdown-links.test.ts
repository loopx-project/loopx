import { test } from 'node:test';
import assert from 'node:assert/strict';
import remarkGfm from 'remark-gfm';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import Markdown from 'react-markdown';
import { pathLinks, threadLinkIndex, threadMentions, trimAutolinkJunk } from '../src/markdown-links.js';
import { placeImages } from '../src/image-places.js';
import { imagePlaces } from '../src/timeline.js';

const render = (text: string) =>
  renderToStaticMarkup(React.createElement(Markdown, { remarkPlugins: [remarkGfm, trimAutolinkJunk] }, text));

test('autolinks do not swallow emphasis markers or CJK punctuation', () => {
  const html = render('打开（或刷新）\n**http://192.0.2.10:8899/**（PID 3174724）：');
  assert.ok(!/%EF%BC%88/.test(html), 'no percent-encoded CJK inside the link: ' + html);
  assert.ok(html.includes('href="http://192.0.2.10:8899/"'), 'the link is the plain address: ' + html);
  assert.ok(html.includes('<strong>'), 'the emphasis is restored: ' + html);
  assert.ok(!/\*\*/.test(html), 'no literal markers remain: ' + html);
});

test('a plain autolink is left alone', () => {
  const html = render('see https://example.com/a for more');
  assert.ok(html.includes('href="https://example.com/a"'), html);
  assert.ok(html.includes('>https://example.com/a</a> for more'), html);
});

test('trailing CJK punctuation is handed back to the text', () => {
  const html = render('见 http://192.0.2.1:8899/，然后继续。');
  assert.ok(html.includes('href="http://192.0.2.1:8899/"'), html);
  assert.ok(html.includes('8899/</a>，然后继续。'), html);
});

test('an autolink keeps the brackets that are part of its address', () => {
  const html = render('see https://en.wikipedia.org/wiki/Rust_(programming_language) for more');
  assert.ok(html.includes('href="https://en.wikipedia.org/wiki/Rust_(programming_language)"'), html);
  assert.ok(html.includes('language)</a> for more'), html);
  // A bracket the address did not open still goes back to the prose.
  const wrapped = render('（见 https://en.wikipedia.org/wiki/Rust_(programming_language)）');
  assert.ok(wrapped.includes('href="https://en.wikipedia.org/wiki/Rust_(programming_language)"'), wrapped);
  assert.ok(wrapped.includes('language)</a>）'), wrapped);
});

test('an explicit document link keeps its full label and HTTPS destination', () => {
  const label = '项目 Advisor / SystemOne 实验交接：换机器恢复与继续操作';
  const html = render(`交接文档：[${label}](https://docs.example.com/docx/handover)。`);
  assert.equal(html, `<p>交接文档：<a href="https://docs.example.com/docx/handover">${label}</a>。</p>`);
});

test('explicit links keep punctuation, stars, titles, and file destinations', () => {
  for (const [label, destination] of [
    ['报告（第一版），继续。', 'https://docs.example.com/report'],
    ['Download!', 'https://docs.example.com/download'],
    ['file_name*', './notes.md'],
    ['文件：第 12 行', '/work/notes.md#L12'],
  ]) {
    assert.equal(render(`[${label}](${destination} "Details")`), `<p><a href="${destination}" title="Details">${label}</a></p>`);
  }
});

test('an explicit link whose label equals its URL is not trimmed', () => {
  const address = 'https://example.com/报告，第一版。';
  assert.equal(render(`[${address}](${address})`), `<p><a href="https://example.com/%E6%8A%A5%E5%91%8A%EF%BC%8C%E7%AC%AC%E4%B8%80%E7%89%88%E3%80%82">${address}</a></p>`);
});

test('angle-bracket autolinks retain explicitly delimited punctuation', () => {
  const address = 'https://example.com/report!';
  assert.equal(render(`<${address}>`), `<p><a href="${address}">${address}</a></p>`);
});

test('reference links keep their full labels and destinations', () => {
  assert.equal(render('[文档：恢复步骤][doc]\n\n[doc]: https://docs.example.com/handover'), '<p><a href="https://docs.example.com/handover">文档：恢复步骤</a></p>');
});

test('www autolinks keep their HTTP prefix when punctuation is trimmed', () => {
  assert.equal(render('www.example.com/report，继续。'), '<p><a href="http://www.example.com/report">www.example.com/report</a>，继续。</p>');
});

test('literal autolink cleanup stays isolated from explicit links in the same paragraph', () => {
  assert.equal(render('[文档：恢复](https://docs.example.com/handover) 和 **https://example.com/report**（进程）'), '<p><a href="https://docs.example.com/handover">文档：恢复</a> 和 <strong><a href="https://example.com/report">https://example.com/report</a></strong>（进程）</p>');
});

// Same promise the thread view makes: every address is kept for the link component to judge.
const keepUrl = (url: string) => url;
const renderPaths = (text: string, there: string[]) =>
  renderToStaticMarkup(React.createElement(Markdown, { remarkPlugins: [remarkGfm, trimAutolinkJunk, pathLinks(path => there.includes(path))], urlTransform: keepUrl }, text));

test('paths an answer writes out become file links when they are there: a `file:` label gives way, a code span that is a whole path too', () => {
  const html = renderPaths('图标在 file: /home/me/icons.png，改的是 `src/App.tsx:12`。', ['/home/me/icons.png', 'src/App.tsx']);
  assert.equal(html, '<p>图标在 <a href="file:///home/me/icons.png">/home/me/icons.png</a>，改的是 <a href="file://src/App.tsx"><code>src/App.tsx:12</code></a>。</p>');
});

test('a path that is not there, one inside a link of its own, and one in a code block stay as written', () => {
  const html = renderPaths('没了的 /tmp/gone.png，[看这里](/home/me/kept.md)，[自己](file:///home/me/mine.png)。\n\n```\ncat /home/me/a.txt\n```', ['/home/me/kept.md', '/home/me/mine.png', '/home/me/a.txt']);
  assert.equal(html, '<p>没了的 /tmp/gone.png，<a href="/home/me/kept.md">看这里</a>，<a href="file:///home/me/mine.png">自己</a>。</p>\n<pre><code>cat /home/me/a.txt\n</code></pre>');
});

test('in the order an answer is read, a path that is there stays one link even with a conversation id inside it; its pictures are still shown and a bare id still leads to its conversation', () => {
  const id = '37958237-dd35-413c-8981-7d0b9ce55234';
  const index = threadLinkIndex([{ id, title: '测试会话' }]);
  const text = `存好了：/tmp/data/attachments/${id}/9a3b.mp4，见图 /tmp/shots/demo.png，另见 ${id}。`;
  const html = renderToStaticMarkup(React.createElement(Markdown, {
    remarkPlugins: [remarkGfm, trimAutolinkJunk, placeImages(imagePlaces(text, ['/tmp/shots'])), pathLinks(path => path.endsWith('.mp4')), threadMentions(index)], urlTransform: keepUrl,
  }, text));
  assert.ok(html.includes(`<a href="file:///tmp/data/attachments/${id}/9a3b.mp4">/tmp/data/attachments/${id}/9a3b.mp4</a>`), html);
  assert.equal(html.match(/thread:\/\//g)?.length, 1, 'only the bare id names a conversation: ' + html);
  assert.match(html, /demo\.png/, 'the picture is still placed: ' + html);
});
