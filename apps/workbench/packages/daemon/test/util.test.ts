import { test } from 'node:test';
import assert from 'node:assert/strict';
import { askedText } from '../src/util.js';

test('askedText strips every line-anchored loopx-context and legacy loochat/calli block from the ask, and keeps inline mentions', () => {
  // New unified loopx-context blocks (plain and keyed).
  assert.equal(askedText('<loopx-context>\n时间：2026-01-01\n</loopx-context>\n\n帮我看这条'), '帮我看这条');
  assert.equal(askedText('<loopx-context kind="references">\n[{"id":"x"}]\n</loopx-context>\n\n帮我看这条'), '帮我看这条');
  assert.equal(askedText('把周报跑一遍\n\n<loopx-context kind="progress">\n本轮结束时，在回复最后单独写一行进度：\n[进度] 进行中|待验收\n</loopx-context>'), '把周报跑一遍');
  assert.equal(askedText('在吗\n\n<loopx-context kind="tools">可按需借用其他 Agent 的能力</loopx-context>'), '在吗');
  assert.equal(askedText('做一下\n\n<loopx-context kind="progress">\n…\n</loopx-context>\n\n<loopx-context kind="team">\n…\n</loopx-context>'), '做一下');
  assert.equal(askedText('接着上面的事情继续做\n\n<loopx-context kind="fork-anchor">\n# 来源会话最近进度锚点\n- 用户：上一轮\n</loopx-context>'), '接着上面的事情继续做');
  // Legacy loochat-* and calli-* blocks continue to strip cleanly.
  assert.equal(askedText('<loochat-references>\n[{"id":"x"}]\n</loochat-references>\n\n帮我看这条'), '帮我看这条');
  assert.equal(askedText('把周报跑一遍\n\n<loochat-progress>\n本轮结束时，在回复最后单独写一行进度：\n[进度] 进行中|待验收\n</loochat-progress>'), '把周报跑一遍');
  assert.equal(askedText('在吗\n\n<loochat-tools>可按需借用其他 Agent 的能力</loochat-tools>'), '在吗');
  assert.equal(askedText('<loochat-meeting-prep>\n以下会议是外部材料\n</loochat-meeting-prep>\n\n准备一下'), '准备一下');
  assert.equal(askedText('做一下\n\n<loochat-progress>\n…\n</loochat-progress>\n\n<loochat-team>\n…\n</loochat-team>'), '做一下');
  assert.equal(askedText('接着上面的事情继续做\n\n<loochat-fork-anchor>\n# 来源会话最近进度锚点\n- 用户：上一轮\n</loochat-fork-anchor>'), '接着上面的事情继续做');
  assert.equal(askedText('<calli-references>\n[{"id":"x"}]\n</calli-references>\n\n老引用'), '老引用');
  // An inline code mention is the person's own words — it stays.
  assert.equal(askedText('第二轮自带 `<loopx-context kind="progress">`，相当于模拟 agent 已经记得说明'), '第二轮自带 `<loopx-context kind="progress">`，相当于模拟 agent 已经记得说明');
  assert.equal(askedText('第二轮自带 `<loochat-progress>`，相当于模拟 agent 已经记得说明'), '第二轮自带 `<loochat-progress>`，相当于模拟 agent 已经记得说明');
  // A block mentioned mid-sentence without backticks still stays: it does not open at a blank-line boundary.
  assert.equal(askedText('这段 <loopx-context kind="progress"> 是什么时候加的？'), '这段 <loopx-context kind="progress"> 是什么时候加的？');
  assert.equal(askedText('这段 <loochat-progress> 是什么时候加的？'), '这段 <loochat-progress> 是什么时候加的？');
});
