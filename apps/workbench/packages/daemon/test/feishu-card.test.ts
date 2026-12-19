import test from 'node:test';
import assert from 'node:assert/strict';
import type { PushKind } from '../src/push.js';
import { CARD_BUDGET, LEAD_CHARS, buildPushCard, clipDetail, colorOf, digestColor, leadOf, oneLine, redactEmails, type CardStage, type PushCardInput } from '../src/feishu-card.js';

const CUT = '…（已截断，完整内容请在 LoopX 查看）';
const URL = 'https://example.invalid/#/thread/t1';
const input = (extra: Partial<PushCardInput> = {}): PushCardInput => ({ kind: 'approval', tag: '等你批准', title: '修复登录', subtitle: 'claude · 09:12', url: URL, ...extra });
/** Every markdown text in a card, in order. */
function texts(card: unknown): string[] {
  const found: string[] = [];
  const walk = (node: unknown) => {
    if (!node || typeof node !== 'object') return;
    if (Array.isArray(node)) { node.forEach(walk); return; }
    const item = node as Record<string, unknown>;
    if (item.tag === 'markdown') found.push(String(item.content));
    Object.values(item).forEach(walk);
  };
  walk(card);
  return found;
}
const fences = (text: string) => text.split('\n').filter(line => /^\s*(`{3,}|~{3,})/.test(line)).length;
const header = (card: Record<string, unknown>) => card.header as { template: string; title: { content: string }; subtitle?: { content: string } };
const body = (card: Record<string, unknown>) => (card.body as { elements: Array<Record<string, any>> }).elements;
const block = (lines = 60) => `\`\`\`ts\n${'const line = 1;\n'.repeat(lines)}\`\`\``;

test('red is a failure, orange waits on the person, blue is worth knowing, green finished', () => {
  const kinds: PushKind[] = ['approval', 'question', 'plan', 'confirmation', 'failure', 'notice', 'scheduled', 'snooze', 'test', 'morning', 'evening'];
  assert.deepEqual(kinds.map(colorOf), ['orange', 'orange', 'orange', 'orange', 'red', 'blue', 'green', 'blue', 'blue', 'blue', 'blue']);
  assert.equal(digestColor([]), 'blue');
  assert.equal(digestColor(['scheduled', 'scheduled']), 'green');
  assert.equal(digestColor(['scheduled', 'notice']), 'blue');
  assert.equal(digestColor(['notice', 'question', 'scheduled']), 'orange');
  assert.equal(digestColor(['question', 'failure']), 'red', 'what broke wins');
});

test('an email address is replaced wholesale; words around an at sign that make no address stay', () => {
  assert.equal(redactEmails('a.b+c@sub.example.co.uk'), '[email]');
  assert.equal(redactEmails('联系 first.last+tag@x-y.example.com，或 admin@example.cn。'), '联系 [email]，或 [email]。');
  assert.equal(redactEmails('todo@home'), 'todo@home');
  assert.equal(redactEmails('@handle @example.com'), '@handle @example.com', 'an at sign with no mailbox in front of it is not an address');
  assert.equal(redactEmails('no at sign'), 'no at sign');
});

test('one line folds whitespace and ends with an ellipsis inside its limit, counted in characters', () => {
  assert.equal(oneLine('  a   b \n c\t'), 'a b c');
  assert.equal(oneLine('abcdef', 6), 'abcdef');
  assert.equal(oneLine('abcdef', 5), 'abcd…');
  assert.equal(oneLine('😀😁😂🤣😃😄', 3), '😀😁…');
  assert.equal(oneLine('', 5), '');
});

test('the opening ends where a line ends, inside 300 characters, and never inside a code block', () => {
  assert.equal(leadOf('短的一句话。'), '短的一句话。');
  assert.equal(leadOf('甲\r\n乙\r丙'), '甲\n乙\n丙');
  const paragraph = leadOf(`${'说明。'.repeat(200)}\n\n结尾一句。`);
  assert.equal([...paragraph].length, LEAD_CHARS, 'a paragraph too long stops at 300 with an ellipsis for its last character');
  assert.ok(paragraph.endsWith('…'));
  const hard = leadOf('字'.repeat(1000));
  assert.equal([...hard].length, LEAD_CHARS, 'an ellipsis takes the place of the last character');
  assert.ok(hard.endsWith('…'));
  const lines = Array.from({ length: 400 }, (_, i) => `第 ${i} 行。`).join('\n');
  const atLine = leadOf(lines);
  assert.ok(!atLine.includes('…') && lines.startsWith(atLine), 'whole lines, no ellipsis');
  assert.ok([...atLine].length <= LEAD_CHARS);
  assert.equal(leadOf(`先说结论。\n\n${block()}\n\n后面还有话。`), '先说结论。', 'a block that would be cut is left to the folded text');
  assert.equal(leadOf(block()), '', 'text that opens with a block too long to fit has no opening');
});

test('the folded text keeps whole lines and closed blocks, and says when it was cut', () => {
  assert.equal(clipDetail('第一行\n第二行\n第三行'), '第一行\n第二行\n第三行');
  assert.equal(clipDetail('第一行\n第二行', 3), `第一行\n\n${CUT}`);
  assert.equal(clipDetail('只有一行很长很长很长', 4), `只有一行\n\n${CUT}`);
  assert.equal(clipDetail(`开头一行。\n${block()}\n结尾。`, 300), `开头一行。\n\n${CUT}`, 'a block that would be cut is left out whole');
  const opened = clipDetail(block(), 300);
  assert.ok(opened.startsWith('```ts\nconst line = 1;\nconst line = 1;'), opened.slice(0, 40));
  assert.ok(opened.endsWith(`\`\`\`\n\n${CUT}`), 'cut inside the opening block, then closed');
  assert.equal(fences(opened), 2);
  assert.equal(clipDetail('```txt\nabc'), '```txt\nabc\n```\n', 'a block left open is closed');
  assert.equal(clipDetail('序\n~~~\nx\n~~~\n尾', 4), `序\n\n${CUT}`, 'tilde fences count too');
});

test('the card is Feishu Card 2.0: a colored header with a status tag, the opening, the folded text, and a button that opens the link', () => {
  const text = `结论一句。\n\n${'说明。'.repeat(200)}\n\n\`\`\`py\nprint(1)\n\`\`\``;
  const { card, stage, bytes } = buildPushCard(input({ kind: 'failure', tag: '一轮失败', text }));
  assert.equal(stage, 'full');
  assert.equal(card.schema, '2.0');
  assert.equal((card.config as { summary: { content: string } }).summary.content, '一轮失败 · 修复登录');
  assert.equal(header(card).template, 'red');
  assert.deepEqual(header(card).title, { tag: 'plain_text', content: '修复登录' });
  assert.deepEqual(header(card).subtitle, { tag: 'plain_text', content: 'claude · 09:12' });
  assert.deepEqual((card.header as any).text_tag_list, [{ tag: 'text_tag', text: { tag: 'plain_text', content: '一轮失败' }, color: 'red' }]);
  const [opening, panel, link] = body(card);
  assert.deepEqual(opening, { tag: 'markdown', content: '结论一句。' });
  assert.equal(panel.tag, 'collapsible_panel'); assert.equal(panel.expanded, false);
  assert.deepEqual(panel.elements, [{ tag: 'markdown', content: text }], 'the whole text folds away');
  assert.equal(link.tag, 'column_set');
  assert.deepEqual(link.columns[0].elements[0], { tag: 'button', text: { tag: 'plain_text', content: '打开' }, type: 'default',
    behaviors: [{ type: 'open_url', default_url: URL, pc_url: URL, android_url: URL, ios_url: URL }] });
  assert.ok(bytes <= CARD_BUDGET);
});

test('short text is the opening itself, with nothing folded away', () => {
  const { card } = buildPushCard(input({ kind: 'notice', tag: '通知你', text: '今晚的部署已经完成。\n\n```sh\nnpm test\n```' }));
  assert.equal(body(card).find(element => element.tag === 'collapsible_panel'), undefined);
  assert.deepEqual(body(card)[0], { tag: 'markdown', content: '今晚的部署已经完成。\n\n```sh\nnpm test\n```' });
  assert.equal(body(card).length, 2);
  const bare = buildPushCard({ kind: 'approval', tag: '等你批准', title: '修复登录' }).card;
  assert.deepEqual(body(bare), [], 'no link, no text: the header says it');
  assert.equal(header(bare).subtitle, undefined);
});

test('a digest lists its lines, counts what it leaves out, and takes the color of its most urgent item', () => {
  const { card, stage } = buildPushCard({ kind: 'digest', tag: '通知汇总', color: digestColor(['question', 'scheduled']), title: '6 条通知',
    lines: ['09:12 通知你 · 修复登录：已复现', '09:15 定时任务完成 · 日报'], omitted: 4, url: URL });
  assert.equal(stage, 'full');
  assert.equal(header(card).template, 'orange');
  assert.equal((card.header as any).text_tag_list[0].color, 'orange');
  assert.deepEqual(body(card)[0], { tag: 'markdown', content: '- 09:12 通知你 · 修复登录：已复现\n- 09:15 定时任务完成 · 日报\n- 另有 4 条' });
  assert.equal(body(card).length, 2);
});

test('a long single line is folded shortened until the card fits under 28 KB', () => {
  const { card, stage, bytes } = buildPushCard(input({ kind: 'notice', tag: '通知你', text: '字'.repeat(20_000) }));
  assert.equal(stage, 'trimmed');
  assert.ok(bytes <= CARD_BUDGET, `${bytes} bytes`);
  const panel = body(card).find(element => element.tag === 'collapsible_panel')!;
  const folded = panel.elements[0].content as string;
  assert.ok(folded.startsWith(`${'字'.repeat(4000)}\n\n${CUT}`));
  assert.equal(body(card)[0].content, `${'字'.repeat(299)}…`);
});

test('as the budget shrinks the card gives up its folded text, then the rest, and never exceeds it', () => {
  const big = input({ kind: 'notice', tag: '通知你', text: ['第一行结论。', ...Array.from({ length: 400 }, (_, i) => `第 ${i} 行说明文字。`)].join('\n') });
  let card = buildPushCard(big);
  assert.equal(card.stage, 'full');
  const stages: CardStage[] = [card.stage];
  for (let step = 0; step < 40 && card.stage !== 'minimal'; step++) {
    const budget = card.bytes - 1;
    const next = buildPushCard(big, budget);
    assert.ok(next.bytes <= budget, `${next.stage} fits ${budget}`);
    assert.ok(next.bytes < card.bytes, 'each step is a smaller card');
    assert.equal(JSON.stringify(buildPushCard(big, budget).card), JSON.stringify(next.card), 'the same input and budget give the same card');
    card = next; stages.push(card.stage);
  }
  assert.deepEqual(stages, ['full', 'trimmed', 'trimmed', 'trimmed', 'trimmed', 'trimmed', 'trimmed', 'summary', 'minimal']);
  for (const content of texts(card.card)) assert.equal(fences(content) % 2, 0, 'no code block left open');
});

test('every stage keeps its fences closed, its opening inside 300 characters, and its address out', () => {
  const text = `结论：联系 owner@example.com。\n\n${block(40)}\n\n${'补充说明。\n'.repeat(400)}\n\`\`\`\n尾巴\`\`\``;
  let card = buildPushCard(input({ kind: 'notice', tag: '通知你', title: '写给 a@b.cn', subtitle: 'agent@x.io · 09:12', text }));
  const seen = new Set<CardStage>();
  for (let step = 0; step < 60 && card.stage !== 'minimal'; step++) {
    seen.add(card.stage);
    assert.ok(card.bytes <= CARD_BUDGET);
    assert.ok(!JSON.stringify(card.card).includes('@'), 'no email address anywhere');
    for (const content of texts(card.card)) assert.equal(fences(content) % 2, 0, content.slice(0, 40));
    const opening = body(card.card).find(element => element.tag === 'markdown')?.content as string | undefined;
    if (opening && card.stage !== 'summary') assert.ok([...opening].length <= LEAD_CHARS, 'the opening stays short');
    card = buildPushCard(input({ kind: 'notice', tag: '通知你', title: '写给 a@b.cn', subtitle: 'agent@x.io · 09:12', text }), card.bytes - 1);
  }
  assert.deepEqual([...seen], ['full', 'trimmed', 'summary']);
});

test('a long title and subtitle are each kept to one shortened line', () => {
  const { card } = buildPushCard(input({ title: `很长的标题`.repeat(60), subtitle: `claude · 09:12\n`.repeat(40) }));
  assert.equal([...header(card).title.content].length, 80);
  assert.ok(header(card).title.content.endsWith('…'));
  assert.equal(header(card).subtitle!.content.includes('\n'), false);
  assert.equal([...header(card).subtitle!.content].length, 120);
});

test('a digest too big for one card gives up lines, then the rest, and is a card under the budget all the way down', () => {
  // Fifty lines of four-byte characters and a long address are more together than Feishu takes. There is no subtitle to give up.
  const digest: PushCardInput = { kind: 'digest', tag: '通知汇总', title: '免打扰期间暂存', lines: Array.from({ length: 50 }, (_, i) => `第 ${i} 条 ${'😀'.repeat(120)}`), url: `https://example.invalid/${'a'.repeat(2000)}` };
  const card = buildPushCard(digest);
  assert.ok(card.bytes <= CARD_BUDGET, `${card.bytes} bytes`); assert.equal(card.stage, 'minimal');
  const lines = String(body(card.card)[0].content).split('\n');
  assert.equal(lines.at(-1), `- 另有 ${51 - lines.length} 条`, 'what it leaves out is counted');
  assert.match(lines.at(-2)!, /^- 第 49 条 /, 'the newest lines are the ones kept');
  assert.equal(body(card.card).at(-1)!.tag, 'column_set', 'the link outlives the lines');
  assert.equal(JSON.stringify(buildPushCard(digest).card), JSON.stringify(card.card), 'the same input gives the same card');
  // Budget after budget, each one under the last card: never over, never nothing.
  const order: CardStage[] = ['full', 'trimmed', 'summary', 'minimal'], widths = new Set<number>();
  let previous = card;
  for (let step = 0; step < 80; step++) {
    const next = buildPushCard(digest, previous.bytes - 1);
    if (JSON.stringify(next.card) === JSON.stringify(previous.card)) break;
    assert.ok(next.bytes <= previous.bytes - 1, `${next.bytes} bytes under a budget of ${previous.bytes - 1}`);
    assert.ok(order.indexOf(next.stage) >= order.indexOf(previous.stage), 'a smaller card has given up more');
    const rows = body(next.card)[0]?.tag === 'markdown' ? String(body(next.card)[0].content).split('\n') : [];
    if (rows.length === 5) widths.add(Math.max(...rows.slice(0, -1).map(row => [...row].length)));
    previous = next;
  }
  // Fewer lines first, then shorter ones: the four that are left give up half their length, and half again, before their place.
  assert.deepEqual([...widths].sort((a, b) => b - a), [122, 62, 32]);
  assert.deepEqual(body(previous.card), [], 'at the bottom there is the header alone');
  assert.equal(JSON.stringify(buildPushCard(digest, previous.bytes - 1).card), JSON.stringify(previous.card));
  assert.equal(buildPushCard(digest, 1).stage, 'minimal', 'under a budget of one byte there still is a card');
});

test('the opening of a push goes before the link does', () => {
  const push = input({ kind: 'notice', tag: '通知你', text: '字'.repeat(400), url: URL });
  let card = buildPushCard(push);
  assert.equal(card.stage, 'full', 'whole at the default budget');
  // The folded text goes first; of what is left, the opening is the first to go, and the link outlives it.
  for (let step = 0; step < 40 && card.stage !== 'minimal'; step++) card = buildPushCard(push, card.bytes - 1);
  assert.equal(card.stage, 'minimal');
  assert.equal(body(card.card).find(element => element.tag === 'markdown'), undefined, 'the opening is what it gave up');
  assert.equal(body(card.card).at(-1)!.tag, 'column_set', 'the link is still there');
  assert.equal(header(card.card).subtitle.content, 'claude · 09:12', 'and so is the subtitle');
  // Of the two, the link is given up first; the header is what a card keeps the longest.
  const gone: string[] = [];
  for (let step = 0; step < 60; step++) {
    const next = buildPushCard(push, card.bytes - 1);
    if (JSON.stringify(next.card) === JSON.stringify(card.card)) break;
    if (body(card.card).at(-1)?.tag === 'column_set' && body(next.card).length === 0) gone.push('link');
    if (header(card.card).subtitle && !header(next.card).subtitle) gone.push('subtitle');
    card = next;
  }
  assert.deepEqual(gone, ['link', 'subtitle']);
});

test('a fence is told from code inside a line, and closed only by its own kind, as long, with nothing after it', () => {
  const inline = '```inline``` at the start of a line is code inside it';
  assert.equal(clipDetail(inline), inline);
  assert.equal(clipDetail('一句\n    ```'), '一句\n    ```', 'four spaces in is an indented block, not a fence');
  assert.equal(clipDetail('~~~\n```\ncode'), '~~~\n```\ncode\n~~~\n', 'backticks do not close a block of tildes');
  assert.equal(clipDetail('````\n```\ncode'), '````\n```\ncode\n````\n', 'a shorter run does not close a longer one');
  assert.equal(clipDetail('```js\ncode\n``` trailing'), '```js\ncode\n``` trailing\n```\n', 'a fence with a word after it does not close');
  assert.equal(clipDetail('```js\ncode\n```   \n尾'), '```js\ncode\n```   \n尾', 'space after it is nothing');
  assert.equal(clipDetail('~~~\n```js\nx\n~~~'), '~~~\n```js\nx\n~~~', 'closed as it is: the inner backticks are content');
  // Short text is the opening itself, and a block it leaves open is closed there too.
  assert.equal(leadOf('一句\n```sh\nnpm test'), '一句\n```sh\nnpm test\n```\n');
  assert.equal(leadOf(inline), inline);
  assert.equal(leadOf('一句\n~~~\nnpm test'), '一句\n~~~\nnpm test\n~~~\n');
});

test('an address in the link or the tag is replaced before the card is built, and a long tag is one short line', () => {
  const { card } = buildPushCard(input({ tag: `写给 x@y.io 的${'标'.repeat(80)}`, url: 'https://example.invalid/#/thread/a@b.cn' }));
  assert.ok(!JSON.stringify(card).includes('@'), 'no address anywhere: Feishu would refuse the whole card');
  const tag = (card.header as any).text_tag_list[0].text.content as string;
  assert.ok(tag.startsWith('写给 [email] 的')); assert.equal([...tag].length, 40); assert.ok(tag.endsWith('…'));
  assert.equal((card.config as { summary: { content: string } }).summary.content, `${tag} · 修复登录`);
  assert.equal(body(card)[0].columns[0].elements[0].behaviors[0].default_url, 'https://example.invalid/#/thread/[email]');
});

test('shared card safety closes fences through nested blockquote prefixes and enforces the component cap', async () => {
  const { countCardComponents, cardFitsBudget, maskFeishuEmails } = await import('../src/lark/card-safety.js');
  const quoted = '> > ```ts\n> > const value = 1;';
  assert.equal(leadOf(quoted), '> > ```ts\n> > const value = 1;\n> > ```\n');
  assert.equal(clipDetail(quoted), '> > ```ts\n> > const value = 1;\n> > ```\n');

  const elements = Array.from({ length: 201 }, () => ({ tag: 'markdown', content: 'x' }));
  assert.equal(countCardComponents({ body: { elements } }), 201);
  assert.equal(cardFitsBudget({ schema: '2.0', body: { elements } }), false);
  assert.equal(cardFitsBudget({ schema: '2.0', body: { elements: elements.slice(0, 200) } }), true);

  const incomplete = `${'a'.repeat(20_000)}@${'b'.repeat(20_000)}`;
  assert.equal(maskFeishuEmails(incomplete), incomplete, 'an invalid address-like run is untouched without catastrophic backtracking');
});
