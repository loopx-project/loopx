import { test } from 'node:test';
import assert from 'node:assert/strict';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import Markdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { rehypeArticleMarks } from '../src/article.js';
import { MARKDOWN_REHYPE_PLUGINS, MARKDOWN_SANITIZE_PLUGINS, preserveNonHtmlTags } from '../src/markdown-html.js';
import { trimAutolinkJunk } from '../src/markdown-links.js';
import { remarkLatexMath } from '../src/markdown-math.js';

const keepUrl = (url: string) => url;

const render = (text: string) =>
  renderToStaticMarkup(
    React.createElement(
      Markdown,
      {
        remarkPlugins: [remarkGfm, remarkLatexMath, trimAutolinkJunk, preserveNonHtmlTags],
        rehypePlugins: MARKDOWN_REHYPE_PLUGINS,
        urlTransform: keepUrl,
      },
      text,
    ),
  );

test('renders inline LaTeX formulas from real prose (Delta, text en-dash, single variables, CJK)', () => {
  const prose = [
    '- 设全量冗余工具 Schema 为 $\\Delta S$（实测 `~10.8K`）',
    '  - 长循环（$T=30\\text{–}100$ 步，如 Coding Agent）',
    '  - 短循环（$T=3\\text{–}6$ 步，如企微 IM Agent）',
    '- 但我们的实验证明该规律受循环深度 $T$ 约束，总成本 $\\text{成本} = \\Delta S \\cdot T$。',
  ].join('\n');

  const html = render(prose);
  assert.ok(!html.includes('katex-error'), html);
  assert.equal((html.match(/class="katex"/g) ?? []).length, 5, html);
  assert.ok(!html.includes('$\\Delta S$'), html);
  assert.ok(!html.includes('$T=30'), html);
  assert.ok(html.includes('成本'), html);
});

test('renders multi-line $$, single-line standalone $$, fenced math, and inline $$ properly', () => {
  const multiline = render('$$\n\\Delta C = \\sum_{t=1}^{T} \\Delta S_t\n$$');
  assert.ok(multiline.includes('katex-display'), multiline);
  assert.ok(!multiline.includes('katex-error'), multiline);

  const singleLineBlock = render('$$E = mc^2$$');
  assert.ok(singleLineBlock.includes('katex-display'), singleLineBlock);
  assert.ok(!singleLineBlock.includes('katex-error'), singleLineBlock);

  const midSentence = render('已知 $$a^2 + b^2 = c^2$$ 成立。');
  assert.ok(midSentence.includes('class="katex"'), midSentence);
  assert.ok(!midSentence.includes('katex-display'), midSentence);

  const fenced = render('```math\n\\frac{a}{b}\n```');
  assert.ok(fenced.includes('katex-display'), fenced);
});

test('supports standard LaTeX \\(...\\) inline and \\[...\\] display delimiters including nested blocks', () => {
  const inline = render('范围 \\(T = 30\\text{–}100\\)，换行 \\(a \\\\ b\\)。');
  assert.equal((inline.match(/class="katex"/g) ?? []).length, 2, inline);
  assert.ok(!inline.includes('katex-display'), inline);
  assert.ok(!inline.includes('katex-error'), inline);

  const block = render('推导：\n\\[\n\\Delta C = \\Delta S \\cdot T\n\\]\n结论。');
  assert.ok(block.includes('katex-display'), block);
  assert.ok(!block.includes('katex-error'), block);

  const inList = render('- 推导：\n  \\[\n  x^2 + y^2 = z^2\n  \\]');
  assert.ok(inList.includes('katex-display'), inList);

  const unclosed = render('未闭合的 \\(x + 1 和普通转义 \\*星号\\* 与 \\$5。');
  assert.ok(!unclosed.includes('class="katex"'), unclosed);
  assert.ok(unclosed.includes('*星号*'), unclosed);
  assert.ok(unclosed.includes('$5'), unclosed);
});

test('does not misparse currency amounts, shell variables, unclosed lines, or code spans as math', () => {
  const cases = [
    '花了 $5 到 $10 美元。',
    '价格区间 $5-$10，或者 $5.00–$10.00。',
    '单价 $ 5 + $ 10 不应变成公式。',
    '环境变量 $HOME 和 $PATH，路径 $HOME/$USER 与 $PATH:$HOME，赋值 $FOO=$BAR。',
    '路径 $HOME/$USER，行内代码 `$T$` 保持原样。',
    '用 $USER 运行 `$T$` 命令。',
    '第一行费用 $5\n第二行费用 $10',
    '行内代码 `$T$` 和 `$\\Delta S$` 保持原样。',
    '```bash\necho "$HOME/$USER"\n```',
  ];

  for (const sample of cases) {
    const html = render(sample);
    assert.ok(!html.includes('class="katex"'), `unexpected katex for: ${sample}\n${html}`);
  }

  // Escaped dollars inside a real math expression remain valid TeX.
  const escapedInsideMath = render('价格表达式 $\\$5 + \\$10 = \\$15$。');
  assert.ok(escapedInsideMath.includes('class="katex"'), escapedInsideMath);
  assert.ok(!escapedInsideMath.includes('katex-error'), escapedInsideMath);
});

test('preserves comparison operators (<, >) inside math without raw-HTML interference', () => {
  const html = render('满足 $0 < x < 1$ 且 $a < b > c$ 时收敛。');
  assert.equal((html.match(/class="katex"/g) ?? []).length, 2, html);
  assert.ok(!html.includes('katex-error'), html);
});

test('handles malformed LaTeX gracefully and blocks XSS in both math and surrounding HTML', () => {
  const bad = render('错误公式 $\\frac{1$ 后面照常显示。');
  assert.ok(bad.includes('katex-error'), bad);
  assert.ok(bad.includes('后面照常显示'), bad);

  const xssMath = render(
    '$\\href{javascript:alert(1)}{click}$ <code class="math-inline">\\href{javascript:alert(1)}{x}</code> <script>alert(1)</script> $x$',
  );
  assert.ok(!/<a[\s>]/i.test(xssMath), xssMath);
  assert.ok(!xssMath.includes('href='), xssMath);
  assert.ok(!xssMath.includes('<script'), xssMath);
  assert.ok(xssMath.includes('class="katex"'), xssMath);
});

test('keeps external quote HTML free of KaTeX DOM and stays compatible with article marks', () => {
  const quote = renderToStaticMarkup(
    React.createElement(
      Markdown,
      {
        remarkPlugins: [remarkGfm, preserveNonHtmlTags],
        rehypePlugins: MARKDOWN_SANITIZE_PLUGINS,
      },
      '深度 $T$ 约束',
    ),
  );
  assert.equal(quote, '<p>深度 $T$ 约束</p>');

  const article = renderToStaticMarkup(
    React.createElement(
      Markdown,
      {
        remarkPlugins: [remarkGfm, remarkLatexMath, preserveNonHtmlTags],
        rehypePlugins: [...MARKDOWN_REHYPE_PLUGINS, rehypeArticleMarks],
      },
      '〔补〕成本公式 $\\Delta S \\cdot T$ 【待补：实测数据】',
    ),
  );
  assert.ok(article.includes('class="writing-added"'), article);
  assert.ok(article.includes('class="katex"'), article);
  assert.ok(article.includes('<span class="writing-todo">待补：实测数据</span>'), article);
});
