import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readdirSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { detectLocale, formatList, locale, LOCALES, parseLocaleChoice, resolveLocale, setLocale, t } from '../src/i18n/index.js';
import { en } from '../src/i18n/locales/en.js';
import { ja } from '../src/i18n/locales/ja.js';
import { zh } from '../src/i18n/locales/zh.js';
import { timeAgo } from '../src/sessions.js';
import { runSummary, type Step } from '../src/timeline.js';

/** Runs `fn` in another language and puts the source language back, so tests stay independent. */
function inLocale<T>(id: 'zh' | 'en' | 'ja', fn: () => T): T {
  setLocale(id);
  try {
    return fn();
  } finally {
    setLocale('zh');
  }
}

test('outside a browser the source language is used', () => {
  assert.equal(locale(), 'zh');
});

test('the first language the hub speaks wins, by its base tag', () => {
  assert.equal(detectLocale(['ja-JP', 'en-US']), 'ja');
  assert.equal(detectLocale(['fr-FR', 'zh-TW', 'en']), 'zh');
  assert.equal(detectLocale(['en-GB']), 'en');
  assert.equal(detectLocale(['zh_CN']), 'zh');
  // Nothing it speaks: English, the widest-read of the three.
  assert.equal(detectLocale(['fr-FR', 'de']), 'en');
  assert.equal(detectLocale([]), 'en');
});

test('a saved choice is read back; anything else follows the system', () => {
  assert.equal(parseLocaleChoice('ja'), 'ja');
  assert.equal(parseLocaleChoice('en'), 'en');
  assert.equal(parseLocaleChoice(null), 'system');
  assert.equal(parseLocaleChoice('fr'), 'system');
  assert.equal(resolveLocale('system', ['ja']), 'ja');
  assert.equal(resolveLocale('en', ['ja']), 'en');
});

test('every language has every message, of the same kind, and none is left blank by mistake', () => {
  const keys = Object.keys(zh).sort();
  for (const [name, messages] of Object.entries({ en, ja })) {
    assert.deepEqual(Object.keys(messages).sort(), keys, `${name} has the same keys as zh`);
    for (const key of keys) {
      const source = zh[key as keyof typeof zh];
      const translated = messages[key as keyof typeof messages];
      assert.equal(typeof translated, typeof source, `${name} ${key} is a ${typeof source}`);
      if (typeof source === 'function') assert.equal((translated as (...a: never[]) => string).length, source.length, `${name} ${key} takes the same arguments`);
      // English leaves a word out where its grammar puts it elsewhere; the source never does.
      if (typeof translated === 'string' && translated === '') assert.ok(name === 'en', `${name} ${key} is empty`);
    }
  }
});

test('each language is offered under its own name', () => {
  assert.deepEqual(LOCALES.map((l) => l.id), ['zh', 'en', 'ja']);
  assert.deepEqual(LOCALES.map((l) => l.name), ['简体中文', 'English', '日本語']);
});

test('messages take their values, and English counts in the plural', () => {
  assert.equal(t('time.minutesAgo', 3), '3 分钟前');
  inLocale('en', () => {
    assert.equal(t('time.minutesAgo', 1), '1 minute ago');
    assert.equal(t('time.minutesAgo', 3), '3 minutes ago');
  });
  inLocale('ja', () => assert.equal(t('time.minutesAgo', 3), '3 分前'));
});

test('escalation approval copy is localized across zh, en, and ja', () => {
  assert.equal(t('loopx.stewardCard.escalation.reason.cwd_outside_goal_workspace'), '单次跨目录授权');
  assert.equal(t('loopx.stewardCard.escalation.reason.permission_escalation'), '单次提权审批');
  assert.equal(t('loopx.stewardCard.escalation.approve'), '批准本次并执行');
  assert.equal(t('loopx.stewardCard.escalation.validMinutes', 30), '30 分钟内有效');
  inLocale('en', () => {
    assert.equal(t('loopx.stewardCard.escalation.reason.cwd_outside_goal_workspace'), 'One-time cross-dir grant');
    assert.equal(t('loopx.stewardCard.escalation.approve'), 'Approve once & run');
    assert.equal(t('loopx.stewardCard.escalation.validMinutes', 1), 'Valid for 1 min');
    assert.equal(t('loopx.stewardCard.escalation.validMinutes', 30), 'Valid for 30 min');
  });
  inLocale('ja', () => {
    assert.equal(t('loopx.stewardCard.escalation.reason.permission_escalation'), '単発権限昇格承認');
    assert.equal(t('loopx.stewardCard.escalation.approve'), '今回のみ承認して実行');
    assert.equal(t('loopx.stewardCard.escalation.validMinutes', 30), 'あと 30 分有効');
  });
});

test('helpers that build sentences follow the language on screen', () => {
  const now = Date.parse('2026-10-17T12:00:00Z');
  const twoHoursAgo = new Date(now - 2 * 3_600_000).toISOString();
  assert.equal(timeAgo(twoHoursAgo, now), '2 小时前');
  assert.equal(inLocale('en', () => timeAgo(twoHoursAgo, now)), '2 hours ago');
  assert.equal(inLocale('ja', () => timeAgo(twoHoursAgo, now)), '2 時間前');

  const step = (id: string, kind: string): Step => ({ id, kind, title: id, status: 'completed', diffs: [] }) as unknown as Step;
  const steps = [step('a', 'read'), step('b', 'read'), step('c', 'search')];
  assert.equal(runSummary(steps).text, '已浏览 2 个文件，搜索 1 次');
  assert.equal(inLocale('en', () => runSummary(steps).text), 'Explored 2 files, searched 1 time');
  assert.equal(inLocale('ja', () => runSummary(steps).text), '2 個のファイルを閲覧、1 回検索');
});

test('lists are joined with the language\'s own separator', () => {
  assert.equal(formatList(['a', 'b', 'c']), 'a、b、c');
  assert.equal(inLocale('en', () => formatList(['a', 'b', 'c'])), 'a, b, c');
});

test('no Chinese is written into the interface outside the dictionaries', () => {
  // What may stay: the daemon's own wording that is parsed back, slash-menu search aliases, the
  // writing mode's marks the agent writes into bodies, and the dictionaries and their language
  // names. Anything else on screen goes through t().
  const allowed = [
    /^i18n\//,
    /^demo\/data\.ts$/,
  ];
  const parsed = /来自 |状态：|注释|评论：|文件：|图片：|附图：|图片[\s\\]|来源：|交接前的会话|另一个会话|（接手）|〔补〕|【待补|\[进度\]|'失败'|'结果'|进行中|待验收|需要你|keywords: \[|^const (?:NEXT_STEP_HEADING|PERSONAL_CONFIRMATION_TEXT|LEGACY_ACCOUNT_QUOTA_SCOPE|SYSTEM_ANSWERS|NOTE_ELSEWHERE|GOAL_SUMMARY_PREFIX|GOAL_COMPLETION_PREFIXES)\b/;
  const offenders: string[] = [];
  const walk = (dir: string, rel = ''): void => {
    for (const entry of readdirSync(dir, { withFileTypes: true })) {
      const path = join(dir, entry.name);
      const name = rel ? `${rel}/${entry.name}` : entry.name;
      if (entry.isDirectory()) walk(path, name);
      else if (/\.tsx?$/.test(entry.name) && !allowed.some((a) => a.test(name))) {
        readFileSync(path, 'utf8').split('\n').forEach((line, i) => {
          if (/[一-鿿]/.test(line) && !parsed.test(line)) offenders.push(`${name}:${i + 1}: ${line.trim()}`);
        });
      }
    }
  };
  walk(new URL('../src', import.meta.url).pathname);
  assert.deepEqual(offenders, []);
});

test('Goal previews and recovery keep the selected option and localized action names', () => {
  for (const { id } of LOCALES) inLocale(id, () => {
    assert.ok(t('loopx.home.tryFirst', 'Plan A').includes('Plan A'));
    assert.ok(t('loopx.home.pair', 'Option A', 'Option B').includes('Option B'));
    assert.ok(t('loopx.home.more', 2, 3).includes('2/3'));
    assert.notEqual(t('loopx.home.previous'), t('loopx.home.latest'));
    assert.notEqual(t('loopx.home.nextIdea'), t('loopx.home.previousIdea'));
  });
  for (const key of ['previous', 'latest', 'previousIdea', 'nextIdea', 'saved', 'readFailed', 'resetBatch', 'resetDraft', 'fresh'] as const) {
    assert.equal(new Set([zh[`loopx.home.${key}`], en[`loopx.home.${key}`], ja[`loopx.home.${key}`]]).size, 3);
  }
});

test('rename labels and failure details are localized for each Goal entrypoint', () => {
  for (const [id, action, label] of [
    ['zh', '重命名目标', '目标名称'], ['en', 'Rename goal', 'Goal name'], ['ja', '目標名を変更', '目標名'],
  ] as const) inLocale(id, () => {
    assert.equal(t('loopx.goal.rename'), action);
    assert.equal(t('loopx.goal.renameLabel'), label);
    assert.ok(t('loopx.goal.renameUnavailable'));
    assert.match(t('loopx.goal.renameFailed', 'Offline'), /Offline/);
  });
});
