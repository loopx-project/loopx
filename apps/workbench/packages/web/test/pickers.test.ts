import { test } from 'node:test';
import assert from 'node:assert/strict';
import { AgentPicker, AgentPickerMenu, agentGroups, effortsForModel, imagesBlocked, modelLoadLabel, modelLoadPercent, modelName, modelRows, modelQueueLabel, modelStatusLabel, offeredAgent, offeredAgents } from '../src/components/Pickers.js';
import { setLocale, t } from '../src/i18n/index.js';
import { isFastSpeed, type AgentInfo, type Api } from '../src/api.js';

/** An agent as the hub lists it: available unless said otherwise, as a daemon reports the CLI on this host. */
const agent = (id: string, extra: Partial<AgentInfo> = {}): AgentInfo => ({
  id, label: id, available: true,
  capabilities: { resume: true, approvals: true, permissionModes: [], effortLevels: [], images: true, deleteSession: true, history: true, quota: false, fork: false },
  ...extra,
});

test('the new-thread picker omits hidden single instances and accounts before grouping', () => {
  const agents = [
    agent('solo', { hidden: true }),
    agent('first', { adapter: 'multi', hidden: true }),
    agent('second', { adapter: 'multi' }),
    agent('third', { adapter: 'multi', hidden: false }),
    agent('gone-1', { adapter: 'gone', hidden: true }),
    agent('gone-2', { adapter: 'gone', hidden: true }),
    agent('legacy'),
  ];
  assert.deepEqual(agentGroups(agents).map(group => group.map(agent => agent.id)), [['second', 'third'], ['legacy']]);
  assert.equal(agents.length, 7, 'settings and existing threads retain the complete catalog');
  assert.deepEqual(agentGroups(agents.map(agent => ({ ...agent, hidden: true }))), []);
  assert.deepEqual(agentGroups(agents.map(agent => ({ ...agent, hidden: false }))).map(group => group.map(agent => agent.id)), [
    ['solo'], ['first', 'second', 'third'], ['gone-1', 'gone-2'], ['legacy'],
  ]);
});

test('the new-thread picker offers only agents this host can start; an unavailable one is left out, not greyed', () => {
  // What the live hub lists: some CLIs installed, some not, one whose daemon predates the field.
  const live = [
    agent('claude', { adapter: 'claude', label: 'Claude Code' }),
    agent('pi', { adapter: 'pi', available: false, unavailableReason: 'not installed' }),
    agent('agy-2', { adapter: 'agy', label: 'Antigravity 2' }),
    agent('agy-3', { adapter: 'agy', label: 'Antigravity 3', available: false }),
    agent('zcode', { adapter: 'zcode', available: false, login: 'terminal' }),
    { ...agent('legacy'), available: undefined } as unknown as AgentInfo,
  ];
  assert.deepEqual(offeredAgents(live).map(a => a.id), ['claude', 'agy-2'], 'installed agents only, in catalog order');
  assert.deepEqual(agentGroups(live).map(group => group.map(a => a.id)), [['claude'], ['agy-2']], 'a group keeps only its startable accounts');
  // A group every one of which is unavailable is not shown at all, and a hidden instance counts for nothing either.
  assert.deepEqual(agentGroups([agent('pi-1', { adapter: 'pi', available: false }), agent('pi-2', { adapter: 'pi', available: false }), agent('claude', { hidden: true })]), []);
  assert.deepEqual(offeredAgents([agent('a', { available: true, hidden: true }), agent('b')]).map(a => a.id), ['b']);
  assert.deepEqual(offeredAgents([]), []);
});

test('a loop narrows the offer to agents that can carry a goal, and one only the goal answer vouches for is still not offered', () => {
  const goal = new Set(['claude', 'codex', 'dsh']);
  const supports = (a: AgentInfo) => goal.has(a.id);
  const live = [agent('claude'), agent('traex'), agent('codex'), agent('dsh', { available: false }), agent('agy-1', { adapter: 'agy' }), agent('agy-2', { adapter: 'agy' })];
  assert.deepEqual(offeredAgents(live, supports).map(a => a.id), ['claude', 'codex'], 'installed and goal-capable: both, not either');
  assert.deepEqual(agentGroups(live, supports).map(group => group.map(a => a.id)), [['claude'], ['codex']], 'the group of agents a loop cannot use is gone');
  assert.deepEqual(offeredAgents(live).map(a => a.id), ['claude', 'traex', 'codex', 'agy-1', 'agy-2'], 'an ordinary conversation still offers every installed agent');
});

test('a kept agent that is no longer offered gives way to the first one that is, and nothing is named when nothing is', () => {
  const live = [agent('pi', { available: false }), agent('claude'), agent('agy', { hidden: true }), agent('codex')];
  assert.equal(offeredAgent(live, 'claude'), 'claude', 'a kept choice that is still offered stays');
  assert.equal(offeredAgent(live, 'codex'), 'codex');
  assert.equal(offeredAgent(live, 'pi'), 'claude', 'an uninstalled CLI falls back to the first offered agent');
  assert.equal(offeredAgent(live, 'agy'), 'claude', 'so does one hidden from the picker');
  assert.equal(offeredAgent(live, 'removed-last-week'), 'claude', 'and one the hub no longer lists');
  assert.equal(offeredAgent(live, ''), 'claude');
  assert.equal(offeredAgent([agent('pi', { available: false })], 'pi'), '', 'nothing offered: no agent id at all');
  assert.equal(offeredAgent([], 'claude'), '');
  // For a loop the kept agent must also carry a goal; the fallback is the first installed one that does.
  const loop = [agent('claude'), agent('traex'), agent('codex')];
  const goal = (a: AgentInfo) => a.id !== 'traex';
  assert.equal(offeredAgent(loop, 'codex', goal), 'codex');
  assert.equal(offeredAgent(loop, 'traex', goal), 'claude', 'installed but unable to carry a goal: not kept');
  assert.equal(offeredAgent([agent('dsh', { available: false }), agent('traex')], 'dsh', (a) => a.id !== 'traex'), '', 'vouched for by the goal answer but not installed: nothing is sent');
});

/** The row labels of a rendered agent menu, in order: what a person opening the picker can pick. */
function menuLabels(html: string): string[] {
  return [...html.matchAll(/<span class="pop-item-label">([^<]*)<\/span>/g)].map((m) => m[1]);
}

test('the open agent menu lists only the agents this host can start, drops a group left empty, and never greys a row', async () => {
  const { createElement } = await import('react');
  const { renderToStaticMarkup } = await import('react-dom/server');
  const live = [
    agent('claude', { adapter: 'claude', label: 'Claude Code' }),
    agent('pi', { adapter: 'pi', label: 'pi', available: false, unavailableReason: 'not installed' }),
    agent('agy-1', { adapter: 'agy', label: 'Antigravity' }),
    agent('agy-2', { adapter: 'agy', label: 'Antigravity 2' }),
    agent('agy-3', { adapter: 'agy', label: 'Antigravity 3', available: false }),
    agent('zcode', { adapter: 'zcode', label: 'ZCode', hidden: true }),
  ];
  const menu = (agents: AgentInfo[], value: string, supports?: (a: AgentInfo) => boolean) => renderToStaticMarkup(createElement(AgentPickerMenu, {
    api: {} as Api, agents, supports, value, onChange() {}, close() {}, openGroup: null, onOpenGroup() {}, adding: null, onAdding() {},
  }));
  const html = menu(live, 'claude');
  assert.deepEqual(menuLabels(html), ['Claude Code', 'Antigravity'], 'installed agents are listed; the uninstalled and hidden ones have no row');
  assert.doesNotMatch(html, /Antigravity 3|>pi<|ZCode/, 'an unavailable or hidden agent is nowhere in the menu, not even as a hint');
  assert.equal(html.includes('disabled'), false, 'no greyed placeholder row');
  assert.equal((html.match(/aria-checked="true"/g) ?? []).length, 1, 'the chosen agent is the one checked');
  assert.match(menu(live, 'agy-2'), /pop-item-hint">Antigravity 2</, 'the group row names the account in use among the startable ones');
  // A loop: the same list, narrowed to the agents that can carry a goal.
  assert.deepEqual(menuLabels(menu(live, 'claude', (a) => a.adapter !== 'agy')), ['Claude Code'], 'a group no loop can use is not shown');
  // Drilled into the group: only its startable accounts.
  const drilled = renderToStaticMarkup(createElement(AgentPickerMenu, {
    api: {} as Api, agents: live, value: 'agy-2', onChange() {}, close() {}, openGroup: 'agy-1', onOpenGroup() {}, adding: null, onAdding() {},
  }));
  assert.deepEqual(menuLabels(drilled), ['Antigravity', 'Antigravity 2']);
});

test('with nothing to offer, the agent menu says so in the locale on screen, and the trigger asks which agent to use', async () => {
  const { createElement } = await import('react');
  const { renderToStaticMarkup } = await import('react-dom/server');
  const none = [agent('pi', { adapter: 'pi', available: false }), agent('zcode', { adapter: 'zcode', available: false }), agent('claude', { hidden: true })];
  const locales = ['zh', 'en', 'ja'] as const;
  const seenCopy = new Set<string>();
  try {
    for (const locale of locales) {
      setLocale(locale);
      const expectedText = t('pickers.noAgents');
      assert.ok(expectedText.length > 0, `${locale}: pickers.noAgents must be non-empty`);
      seenCopy.add(expectedText);
      const html = renderToStaticMarkup(createElement(AgentPickerMenu, {
        api: {} as Api, agents: none, value: 'pi', onChange() {}, close() {}, openGroup: null, onOpenGroup() {}, adding: null, onAdding() {},
      }));
      assert.deepEqual(menuLabels(html), []);
      assert.ok(html.includes(expectedText), `${locale}: the empty menu explains itself`);
      const trigger = renderToStaticMarkup(createElement(AgentPicker, { api: {} as Api, agents: none, value: 'pi', onChange() {} }));
      assert.doesNotMatch(trigger, />pi</, 'the trigger never names an agent that cannot start');
    }
    assert.equal(seenCopy.size, locales.length, 'each locale provides its own empty-agent explanation');
    setLocale('zh');
    // While an agent is offered, the trigger names the chosen one.
    const trigger = renderToStaticMarkup(createElement(AgentPicker, { api: {} as Api, agents: [agent('claude', { label: 'Claude Code' })], value: 'claude', onChange() {} }));
    assert.match(trigger, /Claude Code/);
  } finally { setLocale('zh'); }
});

const claude = [
  { id: 'default', label: 'Default (recommended)', description: 'Opus 5.5' },
  { id: 'opus', label: 'Opus 5.5', description: 'For complex work' },
  { id: 'haiku', label: 'Haiku 5.5' },
];
const pi = [{ id: 'zai/glm', label: 'GLM (zai)' }];

test('with no override, the button shows the model the agent default points at', () => {
  assert.equal(modelName(claude, null), 'Opus 5.5');
  assert.equal(modelName(pi, null), '默认模型');
  assert.equal(modelName([], null), '默认模型');
});

test('a chosen model shows its own label, and an unknown id shows as-is', () => {
  assert.equal(modelName(claude, 'haiku'), 'Haiku 5.5');
  assert.equal(modelName(claude, 'gone-model'), 'gone-model');
});

test('model load follows the selected model and the agent default alias', () => {
  const models = [
    { id: 'default', label: 'Default', description: 'GPT Big', loadPercent: 184 },
    { id: 'big', label: 'GPT Big', loadPercent: 184 },
    { id: 'small', label: 'GPT Small', loadPercent: 0 },
    { id: 'quiet', label: 'Quiet' },
  ];
  assert.equal(modelLoadPercent(models, null), 184);
  assert.equal(modelLoadPercent(models, 'big'), 184);
  assert.equal(modelLoadPercent(models, 'small'), 0, 'zero is a reported load, not missing data');
  assert.equal(modelLoadPercent(models, 'quiet'), undefined);
  assert.equal(modelLoadPercent(models, 'gone'), undefined);
  assert.equal(modelLoadLabel(100), '负载100%');
});

test('model status distinguishes unavailable queues from zero and follows the default model', () => {
  // Ferry metadata is visible before selection; missing numbers must never be presented as zero.
  const models = [
    { id: 'main', label: 'Ferry Main', isDefault: true, loadPercent: 128, queueSize: null },
    { id: 'zero', label: 'Ferry Zero', loadPercent: 0, queueSize: 0 },
    { id: 'unknown', label: 'Ferry Unknown', queueSize: null },
    { id: 'legacy', label: 'Legacy', loadPercent: 18 },
  ];
  assert.equal(modelStatusLabel(models[0]), '负载128% · 排队未提供');
  assert.equal(modelStatusLabel(models[1]), '负载0% · 排队0');
  assert.equal(modelStatusLabel(models[2]), '负载未提供 · 排队未提供');
  assert.equal(modelStatusLabel(models[3]), '负载18%');
  assert.equal(modelStatusLabel(undefined), '');
  assert.equal(modelStatusLabel({ id: 'failed', label: 'Failed', queueSize: null, loadError: true }), '负载读取失败 · 排队未提供');
  const rows = modelRows(models);
  assert.equal(rows[0].label, '默认 · Ferry Main');
  assert.equal(rows[0].hint, '负载128% · 排队未提供');
  assert.equal(rows.find(row => row.value === 'zero')?.hint, '负载0% · 排队0');
  assert.equal(rows.find(row => row.value === 'legacy')?.hint, undefined, 'older catalogs keep their hints unchanged');
});

test('queue positions include observation age without being presented as total queue sizes', () => {
  // A valid observation overrides unavailable total size; the default and named rows share its status.
  const now = 1_793_800_000_000;
  const queued = { id: 'main', label: 'Ferry Main', isDefault: true, loadPercent: 128, queueSize: null, queuePosition: 550, queueObservedAt: now - 120_000 };
  const nonqueued = { id: 'quiet', label: 'Ferry Quiet', loadPercent: 0, queuePosition: 0, queueObservedAt: now };
  assert.equal(modelStatusLabel(queued, now), '负载128% · 排550（2 分钟前）');
  assert.equal(modelStatusLabel(nonqueued, now), '负载0% · 未排队（刚刚）');
  assert.equal(modelStatusLabel({ ...queued, loadPercent: undefined, loadError: true }, now), '负载读取失败 · 排550（2 分钟前）');
  const rows = modelRows([queued, nonqueued], now);
  assert.equal(rows[0].label, '默认 · Ferry Main');
  assert.equal(rows[0].hint, rows[1].hint);
  assert.equal(rows[1].hint, '负载128% · 排550（2 分钟前）');
  assert.equal(rows[2].hint, '负载0% · 未排队（刚刚）');
});

test('queue observations expire even in cached catalogs, while missing and invalid data stay unknown', () => {
  // Stale/missing observations are never rendered as an empty queue, including a previously nonqueued model.
  const now = 1_793_800_000_000;
  const option = { id: 'main', label: 'Main', queuePosition: 5, queueObservedAt: now - 30 * 60_000 };
  assert.equal(modelQueueLabel(option, now), '排5（30 分钟前）');
  assert.equal(modelQueueLabel(option, now + 1), '排队已过期');
  assert.equal(modelQueueLabel({ ...option, queuePosition: 0 }, now + 1), '排队已过期');
  assert.equal(modelQueueLabel({ ...option, queuePosition: null }, now + 1), '排队已过期');
  for (const invalid of [
    { ...option, queuePosition: null, queueObservedAt: now },
    { ...option, queueObservedAt: undefined },
    { ...option, queueObservedAt: now + 1 },
    { ...option, queueObservedAt: NaN },
    { ...option, queuePosition: -1, queueObservedAt: now },
  ]) assert.equal(modelQueueLabel(invalid, now), '排队未知');
  assert.equal(modelStatusLabel({ id: 'unknown', label: 'Unknown', queuePosition: null }, now), '负载未提供 · 排队未知');
  assert.equal(modelQueueLabel({ id: 'legacy', label: 'Legacy' }, now), '');
  assert.equal(modelQueueLabel(undefined, now), '');
});

test('queue positions and observation ages use localized wording and English minute plurals', () => {
  // Position is not a request count; observation time uses the locale's relative-time grammar.
  const now = 1_793_800_000_000;
  const option = { id: 'a', label: 'A', queuePosition: 550, queueObservedAt: now - 60_000 };
  try {
    setLocale('en');
    assert.equal(modelQueueLabel(option, now), 'Queue #550 (1 minute ago)');
    assert.equal(modelQueueLabel(option, now + 60_000), 'Queue #550 (2 minutes ago)');
    assert.equal(modelQueueLabel({ ...option, queuePosition: 0, queueObservedAt: now }, now), 'Not queued (Just now)');
    assert.equal(modelQueueLabel({ ...option, queuePosition: null, queueObservedAt: undefined }, now), 'Queue unknown');
    assert.equal(modelQueueLabel(option, now + 30 * 60_000), 'Queue outdated');
    setLocale('ja');
    assert.equal(modelQueueLabel(option, now), '待機550番（1 分前）');
    assert.equal(modelQueueLabel({ ...option, queuePosition: 0, queueObservedAt: now }, now), '待機なし（たった今）');
    assert.equal(modelQueueLabel({ ...option, queuePosition: null, queueObservedAt: undefined }, now), '待機状態不明');
    assert.equal(modelQueueLabel(option, now + 30 * 60_000), '待機情報期限切れ');
  } finally { setLocale('zh'); }
});

test('model status labels are localized and English queue counts use the right noun', () => {
  // Status wording follows the same locale as the rest of the picker.
  try {
    setLocale('en');
    assert.equal(modelStatusLabel({ id: 'a', label: 'A', loadPercent: 0, queueSize: 1 }), 'Load 0% · 1 queued request');
    assert.equal(modelStatusLabel({ id: 'a', label: 'A', queueSize: 0 }), 'Load unavailable · 0 queued requests');
    assert.equal(modelStatusLabel({ id: 'a', label: 'A', queueSize: null }), 'Load unavailable · Queue unavailable');
    setLocale('ja');
    assert.equal(modelStatusLabel({ id: 'a', label: 'A', loadPercent: 25, queueSize: null }), '負荷25% · 待機数未提供');
  } finally { setLocale('zh'); }
});

test('the agent default is folded into one row, so there is no duplicate default', () => {
  const rows = modelRows(claude);
  assert.deepEqual(rows.map((r) => r.value), [null, 'opus', 'haiku']);
  assert.equal(rows[0].hint, '当前是 Opus 5.5');
  assert.equal(rows.filter((r) => r.label.includes('Default')).length, 0);
});

test('agents without their own default get a plain default row', () => {
  const rows = modelRows(pi);
  assert.deepEqual(rows.map((r) => r.value), [null, 'zai/glm']);
  assert.equal(rows[0].label, '默认模型');
});

test('effort levels follow the model, with the agent default looked up under its own id', () => {
  const models = [
    { id: 'default', label: 'Default', description: 'Opus 5.5', efforts: ['low', 'high', 'max'] },
    { id: 'old', label: 'Opus 4.6', efforts: ['low', 'high'] },
    { id: 'tiny', label: 'Haiku 4.5', efforts: [] },
    { id: 'unknown', label: 'No info' },
  ];
  const agentWide = ['low', 'medium', 'high'];
  assert.deepEqual(effortsForModel(models, null, agentWide), ['low', 'high', 'max']);
  assert.deepEqual(effortsForModel(models, 'old', agentWide), ['low', 'high']);
  assert.deepEqual(effortsForModel(models, 'tiny', agentWide), [], 'a model can have no effort setting');
  assert.deepEqual(effortsForModel(models, 'unknown', agentWide), agentWide, 'missing info falls back');
  assert.deepEqual(effortsForModel([], null, agentWide), agentWide);
});

test('an agent that flags its default model (pi) gets the same treatment as one with a "default" alias', () => {
  const models = [
    { id: 'z/vision', label: 'GLM-4.6V', efforts: ['off', 'low'], images: true },
    { id: 'z/main', label: 'GLM-5.3', efforts: ['low', 'high', 'max'], images: false, isDefault: true },
  ];
  assert.equal(modelName(models, null), 'GLM-5.3');
  assert.deepEqual(effortsForModel(models, null, ['medium']), ['low', 'high', 'max']);
  const rows = modelRows(models);
  assert.deepEqual(rows.map((r) => r.value), [null, 'z/vision', 'z/main'], 'the real model stays selectable by name');
  assert.equal(rows[0].hint, '当前是 GLM-5.3');
});

test('a model that carries a full name shows it under its label, on the default row too', () => {
  // Two gateway models can share one display name; the ID is what tells them apart.
  const models = [
    { id: 'relay/GLM-5.4', label: 'GLM-5.4', fullName: 'relay/GLM-5.4' },
    { id: 'zcode/GLM-5.4', label: 'GLM-5.4', fullName: 'zcode/GLM-5.4', isDefault: true },
    { id: 'zai/glm', label: 'GLM', description: 'zai' },
  ];
  const rows = modelRows(models);
  assert.deepEqual(rows.map((r) => r.hint), ['当前是 GLM-5.4 · zcode/GLM-5.4', 'relay/GLM-5.4', 'zcode/GLM-5.4', 'zai']);
  assert.equal(rows[0].label, '默认', 'the row still names the choice, not the model');
});

test('imagesBlocked says why pictures cannot be sent, and nothing when they can or it is unknown', () => {
  const models = [
    { id: 'a', label: 'Vision', images: true },
    { id: 'b', label: 'TextOnly', images: false, isDefault: true },
    { id: 'c', label: 'Unknown' },
  ];
  assert.equal(imagesBlocked(models, 'a'), null);
  assert.match(imagesBlocked(models, 'b') ?? '', /TextOnly 不能读图片/);
  assert.match(imagesBlocked(models, null) ?? '', /TextOnly/, 'no override means the default model');
  assert.equal(imagesBlocked(models, 'c'), null);
  assert.equal(imagesBlocked([], null), null);
});

test('permissionHint: the middle level means edits only for an agent that cannot ask', async () => {
  const { permissionHint } = await import('../src/permissions.js');
  assert.match(permissionHint('auto_edit', true), /询问/);
  assert.match(permissionHint('auto_edit', false), /拒绝/);
  assert.equal(permissionHint('full_access', false), permissionHint('full_access', true));
  assert.equal(permissionHint('unknown', true), '');
});

test('startingPermission: the agent\'s own default when it has one it supports, else auto_edit', async () => {
  const { startingPermission } = await import('../src/permissions.js');
  assert.equal(startingPermission({ permissionModes: ['auto_edit', 'full_access'], defaultPermissionMode: 'full_access' }), 'full_access');
  assert.equal(startingPermission({ permissionModes: ['ask', 'auto_edit', 'full_access'] }), 'auto_edit');
  assert.equal(startingPermission({ permissionModes: ['auto_edit'], defaultPermissionMode: 'full_access' }), 'auto_edit');
  assert.equal(startingPermission({ permissionModes: ['ask', 'full_access'] }), 'ask');
  assert.equal(startingPermission({ permissionModes: [] }), 'auto_edit');
});

test('a model that cannot see is still offered pictures when the agent can show them to it', async () => {
  const { imagesNote } = await import('../src/components/Pickers.js');
  const models = [
    { id: 'p/plain', label: 'Plain', images: false },
    { id: 'p/blind', label: 'Blind', images: false, imagesVia: 'describe_image' },
    { id: 'p/eyes', label: 'Eyes', images: true },
  ];
  assert.match(imagesBlocked(models, 'p/plain') ?? '', /Plain 不能读图片/);
  assert.equal(imagesBlocked(models, 'p/blind'), null);
  assert.match(imagesNote(models, 'p/blind') ?? '', /Blind 不能直接看图，会用 describe_image/);
  assert.equal(imagesNote(models, 'p/eyes'), null);
  assert.equal(imagesNote(models, 'p/plain'), null);
});

test('speed options follow the selected model and advertise adjustable models', async () => {
  const { speedsForModel } = await import('../src/components/Pickers.js');
  const speeds = [{ id: 'default', label: '标准' }, { id: 'priority', label: '快速', isFast: true }];
  const models = [{ id: 'fast-capable', label: 'Main', isDefault: true, speeds }, { id: 'plain', label: 'Plain' }, { id: 'economy', label: 'Economy', speeds: [{ id: 'flex', label: '经济', isFast: false }] }];
  assert.deepEqual(speedsForModel(models, null), speeds);
  assert.deepEqual(speedsForModel(models, 'plain'), []);
  assert.deepEqual(speedsForModel(models, 'unknown'), []);
  assert.match(modelRows(models).find(row => row.value === 'fast-capable')?.hint ?? '', /可加速/);
  assert.equal(modelRows(models).find(row => row.value === 'economy')?.hint, undefined);
});

test('fast controls accept older Hub catalogs without treating economy or unknown tiers as acceleration', () => {
  for (const id of ['priority', 'fast', 'ultrafast']) {
    const speed = { id, label: id };
    assert.equal(isFastSpeed(speed), true);
    assert.match(modelRows([{ id: 'model', label: 'Model', speeds: [speed] }])[1].hint ?? '', /可加速/);
    assert.equal(isFastSpeed({ ...speed, isFast: false }), false, 'an explicit capability takes precedence');
  }
  for (const id of ['default', 'flex', 'custom-tier']) assert.equal(isFastSpeed({ id, label: id }), false);
  assert.equal(isFastSpeed({ id: 'custom-tier', label: 'Custom', isFast: true }), true);
});

test('context rings stay compact and distinguish unknown, empty and full usage in every locale', async () => {
  const { createElement } = await import('react');
  const { renderToStaticMarkup } = await import('react-dom/server');
  const { UsageMeter } = await import('../src/components/Pickers.js');
  try {
    for (const locale of ['zh', 'en', 'ja'] as const) {
      setLocale(locale);
      for (const percent of [null, 0, 25, 80, 100]) {
        const html = renderToStaticMarkup(createElement(UsageMeter, {
          usage: percent === null ? null : { used: percent * 1000, size: 100000 },
          sample: null,
          api: null,
          threadId: 'thread',
        }));
        assert.match(html, /class="usage/);
        assert.match(html, /aria-label="[^"]+"/);
        assert.equal(html.includes(' high'), percent !== null && percent >= 80);
        assert.equal(html.includes(' unknown'), percent === null);
        assert.equal(html.includes('class="usage-fill"'), percent !== null && percent > 0);
        if (percent !== null) {
          assert.ok(html.includes(`${percent}%`), 'the accessible name includes the current proportion');
          if (percent > 0) assert.ok(html.includes(`stroke-dasharray="${percent} 100"`));
        }
        assert.equal(html.includes('<span>'), false, 'only the ring takes toolbar space');
        assert.equal(html.includes('context-compact'), false, 'details mount only when opened');
      }
    }
  } finally { setLocale('zh'); }
});

test('a CLI without a native catalog exposes no model or effort picker, including member controls', async () => {
  const { createElement } = await import('react');
  const { renderToStaticMarkup } = await import('react-dom/server');
  const { ModelPicker } = await import('../src/components/Pickers.js');
  const props = { catalog: false, models: [], model: null, efforts: [], effort: null, onModel: () => undefined, onEffort: () => undefined };
  assert.equal(renderToStaticMarkup(createElement(ModelPicker, props)), '');
  assert.equal(renderToStaticMarkup(createElement(ModelPicker, { ...props, quietFor: 'CLI instance' })), '');
});

test('a legacy combined model-effort id resolves to its model family and effort', () => {
  const models = [
    { id: 'gemini-4-argon', label: 'Gemini 4 Argon', efforts: ['low', 'medium', 'high'], isDefault: true },
    { id: 'gpt-oss-120b-medium', label: 'GPT-OSS 120B (Medium)', efforts: [] },
  ];
  assert.equal(modelName(models, 'gemini-4-argon-high'), 'Gemini 4 Argon');
  assert.deepEqual(effortsForModel(models, 'gemini-4-argon-high', []), ['low', 'medium', 'high']);
});

test('UsageMeter expands to show window percentage, 3-column request breakdown, compact action, and details toggle', async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  const prevWindow = Object.getOwnPropertyDescriptor(globalThis, 'window');
  const prevDocument = Object.getOwnPropertyDescriptor(globalThis, 'document');
  const prevResizeObserver = Object.getOwnPropertyDescriptor(globalThis, 'ResizeObserver');
  const prevMatchMedia = Object.getOwnPropertyDescriptor(globalThis, 'matchMedia');
  const { createElement } = await import('react');
  const { default: TestRenderer, act } = await import('react-test-renderer');
  const { UsageMeter } = await import('../src/components/Pickers.js');
  const listeners = new Map<string, Set<(e: unknown) => void>>();
  Object.defineProperty(globalThis, 'window', {
    configurable: true,
    value: {
      innerWidth: 390,
      innerHeight: 844,
      addEventListener(type: string, fn: (e: unknown) => void) {
        listeners.set(type, new Set([...(listeners.get(type) ?? []), fn]));
      },
      removeEventListener(type: string, fn: (e: unknown) => void) {
        listeners.get(type)?.delete(fn);
      },
    },
  });
  Object.defineProperty(globalThis, 'document', {
    configurable: true,
    value: {
      body: { nodeType: 1, children: [], createNodeMock: () => null },
      addEventListener() {},
      removeEventListener() {},
    },
  });
  Object.defineProperty(globalThis, 'ResizeObserver', {
    configurable: true,
    value: class { observe() {} disconnect() {} },
  });
  Object.defineProperty(globalThis, 'matchMedia', {
    configurable: true,
    value: () => ({ matches: false, addEventListener() {}, removeEventListener() {} }),
  });
  try {
    setLocale('zh');
    let compacted = 0;
    let renderer!: ReturnType<typeof TestRenderer.create>;
    await act(async () => {
      renderer = TestRenderer.create(createElement(UsageMeter, {
        usage: { used: 124500, size: 272000, cost: { amount: 39.98, currency: 'USD' } },
        sample: { scope: 'request', model: 'gpt-5.4', input: 124500, cacheRead: 85900, cacheWrite: 0, output: 177 },
        api: null,
        threadId: 'thread-usage',
        onCompact: async () => { compacted += 1; },
      }));
    });
    const trigger = renderer.root.findAll((node) => node.type === 'button'
      && typeof node.props.className === 'string'
      && node.props.className.split(/\s+/).includes('usage-trigger'))[0]!;
    assert.match(trigger.props['aria-label'], /46%/);
    await act(async () => { trigger.props.onClick(); });
    const percentEl = renderer.root.findByProps({ className: 'context-percent' });
    assert.equal(percentEl.children.join(''), '46%');
    const usedEl = renderer.root.findByProps({ className: 'usage-used' });
    assert.match(usedEl.children.join(''), /124\.5K \/ 272K · \$39\.98|125K \/ 272K · \$39\.98/);
    const reqLabel = renderer.root.findByProps({ className: 'usage-request-label' });
    assert.match(reqLabel.children.join(''), /gpt-5\.4/);
    const cells = renderer.root.findAllByProps({ className: 'usage-cell' });
    assert.equal(cells.length, 3, 'cacheRead, uncached input, and output render as 3 tiles');
    const detailsBtn = renderer.root.findAllByProps({ className: 'usage-act' }).find((n) => n.props['aria-expanded'] === false);
    assert.ok(detailsBtn, 'details toggle mounts in the footer');
    await act(async () => { detailsBtn.props.onClick(); });
    assert.ok(renderer.root.findAllByProps({ className: 'usage-more' }).length === 1, 'clicking details expands session totals container');
    const compactBtn = renderer.root.findByProps({ className: 'usage-act context-compact' });
    await act(async () => { await compactBtn.props.onClick(); });
    assert.equal(compacted, 1, 'clicking compact triggers onCompact');
    await act(async () => { renderer.unmount(); });
  } finally {
    setLocale('zh');
    if (prevWindow) Object.defineProperty(globalThis, 'window', prevWindow); else Reflect.deleteProperty(globalThis, 'window');
    if (prevDocument) Object.defineProperty(globalThis, 'document', prevDocument); else Reflect.deleteProperty(globalThis, 'document');
    if (prevResizeObserver) Object.defineProperty(globalThis, 'ResizeObserver', prevResizeObserver); else Reflect.deleteProperty(globalThis, 'ResizeObserver');
    if (prevMatchMedia) Object.defineProperty(globalThis, 'matchMedia', prevMatchMedia); else Reflect.deleteProperty(globalThis, 'matchMedia');
  }
});

test('ModelPicker only shows a filter input for more than 10 models, filters case-insensitively, and resets on back or selection', async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  const prevWindow = Object.getOwnPropertyDescriptor(globalThis, 'window');
  const prevDocument = Object.getOwnPropertyDescriptor(globalThis, 'document');
  const prevResizeObserver = Object.getOwnPropertyDescriptor(globalThis, 'ResizeObserver');
  const prevMatchMedia = Object.getOwnPropertyDescriptor(globalThis, 'matchMedia');
  const { createElement } = await import('react');
  const { default: TestRenderer, act } = await import('react-test-renderer');
  const { ModelPicker } = await import('../src/components/Pickers.js');
  Object.defineProperty(globalThis, 'window', {
    configurable: true,
    value: { innerWidth: 1280, innerHeight: 800, addEventListener() {}, removeEventListener() {} },
  });
  Object.defineProperty(globalThis, 'document', {
    configurable: true,
    value: {
      body: { nodeType: 1, children: [], createNodeMock: () => null },
      addEventListener() {},
      removeEventListener() {},
    },
  });
  Object.defineProperty(globalThis, 'ResizeObserver', {
    configurable: true,
    value: class { observe() {} disconnect() {} },
  });
  Object.defineProperty(globalThis, 'matchMedia', {
    configurable: true,
    value: () => ({ matches: false, addEventListener() {}, removeEventListener() {} }),
  });
  try {
    setLocale('en');
    const makeModels = (count: number) => Array.from({ length: count }, (_, idx) => ({
      id: idx === 10 ? 'vendor/alpha-eleven' : `model-${idx + 1}`,
      label: idx === 10 ? 'Omega Eleven' : `Model ${idx + 1}`,
      efforts: ['low', 'high'],
    }));
    const picked: Array<string | null> = [];
    let renderer!: ReturnType<typeof TestRenderer.create>;
    const mount = async (count: number) => {
      await act(async () => {
        renderer = TestRenderer.create(createElement(ModelPicker, {
          models: makeModels(count),
          model: 'model-1',
          efforts: ['low', 'high'],
          effort: 'high',
          onModel: (value) => picked.push(value),
          onEffort() {},
        }));
      });
    };
    const openModelList = async () => {
      const trigger = renderer.root.findAll((n) => n.type === 'button' && String(n.props.className).includes('model-control-trigger'))[0]!;
      await act(async () => { trigger.props.onClick(); });
      const switchBtn = renderer.root.findAllByProps({ className: 'effort-model' })[0];
      if (switchBtn) await act(async () => { switchBtn.props.onClick(); });
    };

    // 10 models: no filter input.
    await mount(10);
    await openModelList();
    assert.equal(renderer.root.findAllByProps({ className: 'pop-search' }).length, 0);
    await act(async () => { renderer.unmount(); });

    // 11 models: filter input shown, filters by id/label, handles empty state, resets on back/selection.
    await mount(11);
    await openModelList();
    const searchInput = () => renderer.root.findByProps({ 'aria-label': t('personal.searchModels') });
    const rows = () => renderer.root.findAllByProps({ role: 'menuitemradio' });
    assert.equal(rows().length, 12, 'default row plus 11 models');

    await act(async () => { searchInput().props.onChange({ target: { value: '  ALPHA-ELEVEN  ' } }); });
    assert.equal(rows().length, 1, 'case-insensitive trimmed id match');

    await act(async () => { searchInput().props.onChange({ target: { value: 'omega' } }); });
    assert.equal(rows().length, 1, 'case-insensitive label match');

    await act(async () => { searchInput().props.onChange({ target: { value: 'no-such-model' } }); });
    assert.equal(rows().length, 0);
    assert.ok(renderer.root.findAll((n) => n.children.includes(t('common.noMatch'))).length > 0);

    // If the catalog shrinks to <= 10 while a query is active, the hidden input must not keep filtering rows.
    await act(async () => {
      renderer.update(createElement(ModelPicker, {
        models: makeModels(10),
        model: 'model-1',
        efforts: ['low', 'high'],
        effort: 'high',
        onModel: (value) => picked.push(value),
        onEffort() {},
      }));
    });
    assert.equal(renderer.root.findAllByProps({ className: 'pop-search' }).length, 0);
    assert.equal(rows().length, 11, 'default row plus all 10 models remain visible');

    // Restore 11 models and verify query resets on back/selection.
    await act(async () => {
      renderer.update(createElement(ModelPicker, {
        models: makeModels(11),
        model: 'model-1',
        efforts: ['low', 'high'],
        effort: 'high',
        onModel: (value) => picked.push(value),
        onEffort() {},
      }));
    });

    await act(async () => { renderer.root.findByProps({ 'aria-label': t('pickers.backToEffort') }).props.onClick(); });
    await act(async () => { renderer.root.findByProps({ className: 'effort-model' }).props.onClick(); });
    assert.equal(searchInput().props.value, '', 'query resets after going back');
    assert.equal(rows().length, 12);

    await act(async () => { searchInput().props.onChange({ target: { value: 'alpha-eleven' } }); });
    await act(async () => { rows()[0]!.props.onClick(); });
    assert.deepEqual(picked, ['vendor/alpha-eleven']);
    await act(async () => { renderer.root.findByProps({ className: 'effort-model' }).props.onClick(); });
    assert.equal(searchInput().props.value, '', 'query resets after selecting a model');
    await act(async () => { renderer.unmount(); });
  } finally {
    setLocale('zh');
    if (prevWindow) Object.defineProperty(globalThis, 'window', prevWindow); else Reflect.deleteProperty(globalThis, 'window');
    if (prevDocument) Object.defineProperty(globalThis, 'document', prevDocument); else Reflect.deleteProperty(globalThis, 'document');
    if (prevResizeObserver) Object.defineProperty(globalThis, 'ResizeObserver', prevResizeObserver); else Reflect.deleteProperty(globalThis, 'ResizeObserver');
    if (prevMatchMedia) Object.defineProperty(globalThis, 'matchMedia', prevMatchMedia); else Reflect.deleteProperty(globalThis, 'matchMedia');
  }
});
