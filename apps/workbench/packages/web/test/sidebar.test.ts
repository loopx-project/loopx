import { test } from 'node:test';
import assert from 'node:assert/strict';
import type { ExternalSession, Section, Thread } from '../src/api.js';
import { boardStage, buildActivity, buildMerged, buildSidebar, buildWorkspaceChips, classifySidebarOriginal, classifySidebarSession, clampSidebarWidth, compareBranches, externalThreadRow, forkGroupsByRoot, groupLoopsByGoal, initialDraftMain, isHotFork, isLoopxRow, isSecondaryWorkspace, layoutWorkspaceStrip, locateThreadInSidebar, markTerms, ownRows, navOverflow, defaultSidebarWidth, partitionLoopGoalGroups, partitionSidebarStatusGroups, resolveSidebarTabKind, savedKindFilter, savedSidebarWidth, searchTerms, SIDEBAR_MAX_WIDTH, SIDEBAR_MIN_WIDTH, sidebarAttentionCount, sliceParallelBranches, snoozeTimeLabel, taggedAgents, teamMembersByRoot, threadAttention, threadSidebarKind, visibleWorkspaceChips, withExternalSessions, type HostSource, type WorkspaceChip } from '../src/sidebar.js';
import { folderName } from '../src/paths.js';
import { threadMark } from '../src/notices.js';

let clock = 0;
function thread(id: string, over: Partial<Thread> = {}): Thread {
  clock += 1;
  return {
    id,
    agent: 'claude',
    cwd: '/work/code',
    title: id,
    agentSessionId: null,
    preview: null,
    status: 'idle',
    pinned: false,
    permissionMode: 'auto_edit',
    model: null,
    effort: null,
    archivedAt: null,
    sectionId: null,
    forkedFrom: null,
    unread: false,
    terminalActivity: false,
    waiting: false,
    queued: [],
    resumeCommand: null,
    createdAt: '2026-01-01T00:00:00Z',
    // Later calls are older, like the server's newest-first order.
    updatedAt: new Date(Date.UTC(2026, 0, 1) - clock * 1000).toISOString(),
    ...over,
    // Unless a test says otherwise, the directory is not reached through a symlink.
    cwdReal: over.cwdReal ?? over.cwd ?? '/work/code',
  };
}
const sections: Section[] = [
  { id: 's2', name: '调研', position: 2 },
  { id: 's1', name: '支付重构', position: 1 },
];
const ids = (list: Thread[]) => list.map((t) => t.id);

test('the desktop sidebar width is rounded, bounded and restored safely', () => {
  assert.equal(clampSidebarWidth(180), SIDEBAR_MIN_WIDTH);
  assert.equal(clampSidebarWidth(360.6), 361);
  assert.equal(clampSidebarWidth(900), SIDEBAR_MAX_WIDTH);
  assert.equal(savedSidebarWidth(null), null, 'nothing dragged: the width follows the window');
  assert.equal(savedSidebarWidth('not-a-width'), null);
  assert.equal(savedSidebarWidth('420'), 420);
  assert.equal(savedSidebarWidth('999'), SIDEBAR_MAX_WIDTH);
});

test('until it is dragged, the sidebar takes a quarter of the window, between 288 and 360', () => {
  assert.equal(defaultSidebarWidth(1024), 288);
  assert.equal(defaultSidebarWidth(1280), 320);
  assert.equal(defaultSidebarWidth(1440), 360);
  assert.equal(defaultSidebarWidth(2560), 360);
});

test('each thread appears once: pinned first, then its section, then its project', () => {
  const model = buildSidebar(
    [thread('a', { pinned: true, sectionId: 's1' }), thread('b', { sectionId: 's1' }), thread('c'), thread('d', { cwd: '/work/other' })],
    sections,
    '',
  );
  assert.deepEqual(ids(model.pinned), ['a']);
  assert.deepEqual(model.sections.map((s) => [s.section.name, ids(s.threads)]), [['支付重构', ['b']], ['调研', []]]);
  assert.deepEqual(model.projects.map((p) => [p.name, ids(p.threads)]), [['code', ['c']], ['other', ['d']]]);
  assert.equal(model.count, 4);
});

test('sections follow their position; empty ones stay visible so threads can be filed into them', () => {
  const model = buildSidebar([], sections, '');
  assert.deepEqual(model.sections.map((s) => s.section.id), ['s1', 's2']);
});

test('a thread whose section no longer exists goes back under its project', () => {
  const model = buildSidebar([thread('x', { sectionId: 'deleted' })], sections, '');
  assert.deepEqual(model.projects.map((p) => ids(p.threads)), [['x']]);
});

test('done threads gather at the bottom, finished first, ahead of any pin or section', () => {
  const model = buildSidebar([
    thread('fresh', { pinned: true }),
    thread('newer-done', { doneAt: '2026-01-03T10:00:00Z', pinned: true, sectionId: 's1' }),
    thread('older-done', { doneAt: '2026-01-01T10:00:00Z', cwd: '/work/other' }),
  ], sections, '');
  assert.deepEqual(ids(model.done), ['newer-done', 'older-done']);
  assert.deepEqual(ids(model.pinned), ['fresh']);
  assert.deepEqual(model.sections.map((s) => ids(s.threads)), [[], []]);
  assert.deepEqual(model.projects.map((p) => ids(p.threads)), []);
  assert.equal(model.count, 3);
  const found = buildSidebar([thread('newer-done', { doneAt: '2026-01-03T10:00:00Z' }), thread('fresh')], sections, 'newer');
  assert.deepEqual(ids(found.done), ['newer-done']);
  assert.deepEqual(ids(found.pinned), []);
});

test('projects are ordered by their most recent thread', () => {
  const newest = thread('n', { cwd: '/work/b' });
  const older = thread('o', { cwd: '/work/a' });
  assert.deepEqual(buildSidebar([newest, older], [], '').projects.map((p) => p.name), ['b', 'a']);
  assert.deepEqual(buildSidebar([older, newest], [], '').projects.map((p) => p.name), ['b', 'a']);
});

test('search matches title or directory, ignores case, and hides sections with no match', () => {
  const list = [thread('Fix Login', { sectionId: 's1' }), thread('other'), thread('z', { cwd: '/work/LOGIN-service' })];
  const model = buildSidebar(list, sections, ' login ');
  assert.deepEqual(model.sections.map((s) => s.section.name), ['支付重构']);
  assert.deepEqual(model.projects.map((p) => p.name), ['LOGIN-service']);
  assert.equal(model.count, 2);
  assert.equal(buildSidebar(list, sections, 'nothing').count, 0);
});

test('one folder reached by two spellings is one project', () => {
  // The newer thread came from the agent, which reports the directory with symlinks resolved.
  const imported = thread('imported', { cwd: '/data/home/me/code', cwdReal: '/data/home/me/code' });
  const older = thread('older', { cwd: '/home/me/code', cwdReal: '/data/home/me/code' });
  const elsewhere = thread('elsewhere', { cwd: '/home/me/code-old', cwdReal: '/data/home/me/code-old' });
  const model = buildSidebar([imported, older, elsewhere], [], '');
  assert.deepEqual(model.projects.map((p) => [p.name, ids(p.threads)]), [['code', ['imported', 'older']], ['code-old', ['elsewhere']]]);
  assert.equal(model.projects[0].key, '/data/home/me/code');
  assert.equal(model.projects[0].cwd, '/data/home/me/code', 'the group shows the spelling of its most recent thread');
});

test('a mark several agents share gets the name only on the agents after its first one', () => {
  // Two accounts of one CLI, another agent, and one from a daemon that sends no marks.
  const agents = [{ id: 'claude', icon: 'M0 0h1' }, { id: 'claude-2', icon: 'M0 0h1' }, { id: 'pi', icon: 'M2 2h1' }, {}, {}];
  assert.deepEqual([...taggedAgents(agents)], ['claude-2']);
  assert.equal(taggedAgents([{ id: 'claude', icon: 'M0 0h1' }, { id: 'pi', icon: 'M2 2h1' }]).size, 0);
});

test('by activity: what wants attention or is at work comes first, the rest by the day it last moved', () => {
  // Local times, so the days fall the same in any time zone.
  const now = new Date(2026, 9, 12, 15, 0);
  const at = (daysAgo: number, hour = 12) => new Date(2026, 9, 12 - daysAgo, hour).toISOString();
  const list = [
    thread('pinned-old', { pinned: true, sectionId: 's1', updatedAt: at(40) }),
    thread('running', { status: 'running', updatedAt: at(0, 14) }),
    thread('today-late', { updatedAt: at(0, 13) }),
    thread('unread-old', { unread: true, updatedAt: at(3) }),
    thread('today-early', { updatedAt: at(0, 1) }),
    thread('yesterday', { updatedAt: at(1, 23) }),
    thread('waiting', { status: 'running', waiting: true, updatedAt: at(0, 9) }),
    thread('week', { updatedAt: at(7) }),
    thread('unread-new', { unread: true, status: 'error', updatedAt: at(0, 10) }),
    thread('month', { updatedAt: at(8) }),
    thread('failed-and-seen', { status: 'error', updatedAt: at(2) }),
  ];
  const model = buildActivity(list, '', now, null);
  assert.deepEqual(model.groups.map((g) => [g.label, ids(g.threads)]), [
    ['优先级', ['waiting', 'unread-new', 'unread-old', 'running']],
    ['今天', ['today-late', 'today-early']],
    ['昨天', ['yesterday']],
    ['过去 7 天', ['failed-and-seen', 'week']],
    ['过去 30 天', ['month']],
    ['更早', ['pinned-old']],
  ]);
  assert.equal(model.count, list.length);

  // The thread on screen is being read: its unread mark does not hold it at the top.
  const reading = buildActivity(list, '', now, 'unread-old');
  assert.deepEqual(ids(reading.groups[0].threads), ['waiting', 'unread-new', 'running']);
  assert.deepEqual(ids(reading.groups.find((g) => g.key === 'week')!.threads), ['failed-and-seen', 'unread-old', 'week']);

  const found = buildActivity(list, 'UNREAD', now, null);
  assert.deepEqual(found.groups.map((g) => [g.label, ids(g.threads)]), [['优先级', ['unread-new', 'unread-old']]]);
  assert.equal(found.count, 2);
  assert.deepEqual(buildActivity([], '', now, null), { groups: [], done: [], count: 0 });
});

test('by activity: finished threads leave the day order for the bottom fold, newest finish first', () => {
  const now = new Date(2026, 9, 12, 15, 0);
  const at = (daysAgo: number, hour = 12) => new Date(2026, 9, 12 - daysAgo, hour).toISOString();
  const list = [
    thread('busy', { updatedAt: at(0, 10) }),
    thread('newer-done', { doneAt: at(0, 9), updatedAt: at(0, 9), status: 'error' }),
    thread('older-done', { doneAt: at(3), updatedAt: at(3) }),
  ];
  const model = buildActivity(list, '', now, null);
  assert.deepEqual(model.groups.map((g) => [g.label, ids(g.threads)]), [['今天', ['busy']]]);
  assert.deepEqual(ids(model.done), ['newer-done', 'older-done']);
  assert.equal(model.count, 3);
  const hit = buildActivity(list, 'NEWER', now, null);
  assert.deepEqual(ids(hit.done), ['newer-done']);
  assert.deepEqual(hit.groups.map((g) => ids(g.threads)), []);
});

test('pages beyond the first two sit behind the "more" button unless on screen or still live', () => {
  const pages = [
    { key: 'schedules', active: false },
    { key: 'desktop', active: false, live: false },
    { key: 'board', active: false },
  ];
  assert.deepEqual(navOverflow(pages), { shown: [], hidden: pages });
  // The page on screen and a desktop still connected stay rows of their own, in their order.
  assert.deepEqual(navOverflow([
    { key: 'schedules', active: true },
    { key: 'desktop', active: false, live: true },
    { key: 'board', active: false },
  ]), {
    shown: [{ key: 'schedules', active: true }, { key: 'desktop', active: false, live: true }],
    hidden: [{ key: 'board', active: false }],
  });
  assert.deepEqual(navOverflow([]), { shown: [], hidden: [] });
});

test('threads in no project sit together after the projects, unless pinned or filed in a section', () => {
  const model = buildSidebar(
    [
      thread('s1', { scratch: true, cwd: '/data/scratch/2026-10-12-aaaa' }),
      thread('p', { cwd: '/work/code' }),
      thread('s2', { scratch: true, cwd: '/data/scratch/2026-10-12-bbbb' }),
      thread('s3', { scratch: true, pinned: true, cwd: '/data/scratch/2026-10-12-cccc' }),
      thread('s4', { scratch: true, sectionId: 's1', cwd: '/data/scratch/2026-10-12-dddd' }),
    ],
    sections,
    '',
  );
  assert.deepEqual(ids(model.scratch), ['s1', 's2']);
  assert.deepEqual(model.projects.map((p) => p.name), ['code'], 'each scratch folder is not a project of its own');
  assert.deepEqual(ids(model.pinned), ['s3']);
  assert.deepEqual(ids(model.sections[0].threads), ['s4']);
});

test('the searched words are marked in a found passage, whatever their case and however they overlap', () => {
  assert.deepEqual(searchTerms('  Quota  额度 quota '), ['quota', '额度']);
  assert.deepEqual(markTerms('The Quota Board 的额度', 'quota 额度'), [
    { text: 'The ', hit: false }, { text: 'Quota', hit: true }, { text: ' Board 的', hit: false }, { text: '额度', hit: true },
  ]);
  // The longer word wins where two start at the same place.
  assert.deepEqual(markTerms('额度看板', '额度 额度看板'), [{ text: '额度看板', hit: true }]);
  assert.deepEqual(markTerms('没有命中', '别的'), [{ text: '没有命中', hit: false }]);
  assert.deepEqual(markTerms('原样', '  '), [{ text: '原样', hit: false }]);
});

test('threadAttention: waits first, in the kind asked, then results nobody has looked at', () => {
  assert.deepEqual(threadAttention(thread('a', { waiting: true, waitingReason: 'approval', unread: true, status: 'running' }), null), { kind: 'approval' });
  assert.deepEqual(threadAttention(thread('a', { waiting: true, waitingReason: 'question' }), null), { kind: 'question' });
  assert.deepEqual(threadAttention(thread('a', { waiting: true, waitingReason: 'plan' }), null), { kind: 'plan' });
  // Older daemons only say that something is awaited.
  assert.deepEqual(threadAttention(thread('a', { waiting: true }), null), { kind: 'approval' });
  // A wait stays a wait on screen: it is the thread asking, not news.
  assert.deepEqual(threadAttention(thread('a', { waiting: true, waitingReason: 'question' }), 'a'), { kind: 'question' });
  assert.deepEqual(threadAttention(thread('a', { unread: true, status: 'error' }), null), { kind: 'error' });
  assert.deepEqual(threadAttention(thread('a', { unread: true }), null), { kind: 'unread' });
  assert.equal(threadAttention(thread('a', { unread: true, status: 'error' }), 'a'), null, 'the thread on screen is being read');
  assert.equal(threadAttention(thread('a', { status: 'error' }), null), null, 'a failure already looked at wants nothing');
  assert.equal(threadAttention(thread('a', { status: 'running' }), null), null);
});

test('the sidebar dot, the activity order and threadAttention agree', () => {
  const cases = [
    thread('w', { waiting: true, waitingReason: 'approval', status: 'running' }),
    thread('e', { unread: true, status: 'error' }),
    thread('u', { unread: true }),
    thread('r', { status: 'running' }),
    thread('i'),
  ];
  const marks = cases.map((c) => threadMark(c, false));
  assert.deepEqual(marks, ['waiting', 'error', 'unread', 'running', null]);
  const priority = buildActivity(cases, '', new Date('2026-01-02T00:00:00Z'), null).groups.find((g) => g.key === 'priority')!;
  assert.deepEqual(priority.threads.map((x) => x.id), ['w', 'e', 'u', 'r']);
  assert.deepEqual(cases.map((c) => threadAttention(c, null)?.kind ?? null), ['approval', 'error', 'unread', null, null]);
});

test('the merged list puts every machine in one activity order, names where each thread is, and keeps team members under their lead', () => {
  const now = new Date('2026-10-21T12:00:00');
  const th = (id: string, at: string, extra: Partial<Thread> = {}) => ({ id, title: id, cwd: '/w/p', agent: 'pi', status: 'idle', updatedAt: at, ...extra }) as Thread;
  const sources: HostSource[] = [
    { hostId: null, label: '本机', state: 'live', at: '2026-10-21T11:59:00', threads: [th('here', '2026-10-21T11:00:00'), th('lead', '2026-10-20T10:00:00', { coordination: { rootId: 'lead' } as Thread['coordination'] }), th('member', '2026-10-21T11:30:00', { coordination: { rootId: 'lead' } as Thread['coordination'] })] },
    { hostId: 'devbox', label: 'devbox', state: 'live', at: '2026-10-21T11:59:00', threads: [th('there', '2026-10-21T11:40:00'), th('asks', '2026-10-19T09:00:00', { waiting: true })] },
    { hostId: 'gpu', label: 'gpu', state: 'offline', at: '2026-10-20T08:00:00', threads: [th('old', '2026-10-20T07:00:00')] },
    { hostId: 'new', label: 'new', state: 'loading', at: null, threads: [] },
    { hostId: 'warm', label: 'warm', state: 'cached', at: '2026-10-21T11:00:00', threads: [] },
  ];
  const model = buildMerged(sources, '', now, 'here');
  const flat = model.groups.flatMap((g) => g.items.map((i) => `${g.key}:${i.hostId ?? 'local'}:${i.thread.id}`));
  assert.deepEqual(flat, ['priority:devbox:asks', 'today:devbox:there', 'today:local:here', 'yesterday:local:lead', 'yesterday:gpu:old']);
  assert.equal(model.count, 5, 'the member is under its lead, not a row of its own');
  assert.deepEqual(model.notes.map((n) => `${n.hostId}:${n.state}`), ['gpu:offline', 'new:loading'], 'a remembered list being refreshed needs no note');
  assert.deepEqual(buildMerged(sources, 'there', now, null).groups.flatMap((g) => g.items.map((i) => i.thread.id)), ['there']);
  const finished = buildMerged([
    { hostId: null, label: '本机', state: 'live', at: null, threads: [th('local-done', '2026-10-21T11:00:00', { doneAt: '2026-10-21T10:00:00' })] },
    { hostId: 'devbox', label: 'devbox', state: 'live', at: null, threads: [th('remote-done', '2026-10-20T11:00:00', { doneAt: '2026-10-20T11:30:00' })] },
  ], '', now, null);
  assert.deepEqual(finished.done.map((i) => `${i.hostId}:${i.thread.id}`), ['null:local-done', 'devbox:remote-done']);
  assert.deepEqual(finished.groups.flatMap((g) => g.items), []);
});

test('snooze: a quiet thread joins no attention surface until its time passes, except unread failures', () => {
  const until = new Date(Date.now() + 3600_000).toISOString();
  assert.equal(threadAttention(thread('a', { waiting: true, waitingReason: 'approval', snoozedUntil: until }), null), null);
  assert.equal(threadAttention(thread('a', { unread: true, snoozedUntil: until }), null), null);
  assert.equal(boardStage(thread('a', { waiting: true, waitingReason: 'approval', snoozedUntil: until })), 'review', 'the board does not count a snoozed wait as blocked');
  assert.equal(threadMark(thread('a', { unread: true, snoozedUntil: until }), false), null, 'no dot while quiet');
  // Unread failure breaks through snooze across attention, sidebar mark, activity and board.
  const failedSnoozed = thread('f', { status: 'error', unread: true, snoozedUntil: until });
  assert.deepEqual(threadAttention(failedSnoozed, null), { kind: 'error' });
  assert.equal(threadAttention(failedSnoozed, 'f'), null, 'an open failed thread is being read right now');
  assert.equal(threadMark(failedSnoozed, false), 'error');
  assert.equal(boardStage(failedSnoozed), 'blocked');
  assert.equal(threadAttention(thread('seen-err', { status: 'error', unread: false, snoozedUntil: until }), null), null, 'a seen failure stays quiet while snoozed');
  assert.deepEqual(threadAttention(thread('a', { unread: true, snoozedUntil: new Date(Date.now() - 1000).toISOString() }), null), { kind: 'unread' });
  assert.deepEqual(threadAttention(thread('a', { unread: true }), null), { kind: 'unread' });
  assert.equal(snoozeTimeLabel(new Date('2026-01-02T09:05:00').toISOString(), new Date('2026-01-02T08:00:00')), '09:05');
  assert.equal(snoozeTimeLabel(new Date('2026-01-03T09:00:00').toISOString(), new Date('2026-01-02T08:00:00')), '1/3 09:00');
});

test("a machine's sessions mix into the list by their time, as threads of their directory", () => {
  const session = (sessionId: string, cwd: string, at: string | null): ExternalSession =>
    ({ agent: 'claude', sessionId, cwd, title: `terminal ${sessionId}`, updatedAt: at });
  const newest = thread('n', { cwd: '/work/code', updatedAt: '2026-03-03T10:00:00Z' });
  const oldest = thread('o', { cwd: '/work/code', updatedAt: '2026-03-01T10:00:00Z' });
  const merged = withExternalSessions([newest, oldest], [
    session('mid', '/work/code', '2026-03-02T10:00:00Z'),
    session('other-dir', '/work/other', '2026-03-04T10:00:00Z'),
    session('nodate', '/work/code', null),
  ]);
  // By time, whatever kind of row it is; undated sessions go last, as the daemon orders them.
  assert.deepEqual(ids(merged), ['ext:claude:other-dir', 'n', 'ext:claude:mid', 'o', 'ext:claude:nodate']);
  const model = buildSidebar(merged, [], '');
  assert.deepEqual(model.projects.map((p) => [p.name, ids(p.threads)]), [['other', ['ext:claude:other-dir']], ['code', ['n', 'ext:claude:mid', 'o', 'ext:claude:nodate']]]);
  // The row carries what a click needs to import it.
  assert.equal(externalThreadRow(session('mid', '/w', null)).external?.sessionId, 'mid');
  // Threads alone come through unchanged.
  const alone = [newest];
  assert.equal(withExternalSessions(alone, []), alone);
});

test('the row menu places a thread in the board column the board would', () => {
  const at = '2026-11-10T00:00:00.000Z';
  assert.equal(boardStage(thread('idle')), 'review');
  assert.equal(boardStage(thread('read', { unread: true })), 'review');
  assert.equal(boardStage(thread('reported', { report: { stage: 'doing', note: '', at } })), 'doing');
  assert.equal(boardStage(thread('running', { status: 'running', report: { stage: 'review', note: '', at } })), 'doing');
  assert.equal(boardStage(thread('waiting', { status: 'running', waiting: true })), 'blocked');
  assert.equal(boardStage(thread('failed', { status: 'error', unread: true })), 'blocked');
  assert.equal(boardStage(thread('done', { doneAt: at, waiting: true })), 'done');
  assert.equal(boardStage(thread('later', { report: { stage: 'backlog', note: '', at, by: 'user' } })), 'backlog');
  assert.equal(boardStage(thread('later-unread', { unread: true, report: { stage: 'backlog', note: '', at, by: 'user' } })), 'backlog');
  assert.equal(boardStage(thread('later-run', { status: 'running', report: { stage: 'backlog', note: '', at, by: 'user' } })), 'doing');
  assert.equal(boardStage(thread('later-wait', { waiting: true, report: { stage: 'backlog', note: '', at, by: 'user' } })), 'blocked');
  assert.equal(boardStage(thread('later-done', { doneAt: at, report: { stage: 'backlog', note: '', at, by: 'user' } })), 'done');
});

test('the LoopX filter keeps threads and not-yet-imported sessions that belong to a Goal, deleted Goals included', () => {
  const info = { goalId: 'g', goalTitle: 'G', basis: 'content' as const, source: 'bootstrap' };
  const goalThread = thread('t1', { loopxInfo: info });
  const plainThread = thread('t2', {});
  const goalSession = externalThreadRow({ agent: 'codex', sessionId: 's1', cwd: '/w', title: 'x', updatedAt: null, loopx: { ...info, missing: true } });
  const plainSession = externalThreadRow({ agent: 'codex', sessionId: 's2', cwd: '/w', title: 'y', updatedAt: null });
  assert.deepEqual([goalThread, plainThread, goalSession, plainSession].filter(isLoopxRow).map((r) => r.id), ['t1', 'ext:codex:s1']);
  const goalFork = thread('t1-fork', { forkGroup: 't1', forkKind: 'handoff' });
  const plainMember = thread('t2-member', {});
  const goalChild = thread('t1-child', {});
  assert.equal(threadSidebarKind('t1', [goalThread, plainThread]), 'main');
  assert.equal(threadSidebarKind('t2', [goalThread, plainThread]), 'ordinary');
  assert.equal(threadSidebarKind('t1-fork', [goalThread, plainThread], { forks: new Map([['t1', [{ thread: goalFork }]]]) }), 'main');
  assert.equal(threadSidebarKind('t2-member', [goalThread, plainThread], { members: new Map([['t2', [plainMember]]]) }), 'ordinary');
  assert.equal(threadSidebarKind('t1-child', [goalThread, plainThread], { dispatchedChildren: new Map([['t1', [goalChild]]]) }), 'main');
  assert.equal(threadSidebarKind('missing', [goalThread, plainThread]), null);
  assert.equal(resolveSidebarTabKind({ stored: null, selectedKind: null, rows: [goalThread, plainThread] }), 'main');
  assert.equal(resolveSidebarTabKind({ stored: null, selectedKind: null, rows: [plainThread] }), 'main');
  assert.equal(resolveSidebarTabKind({ stored: null, selectedKind: null, rows: [goalThread] }), 'main');
  assert.equal(resolveSidebarTabKind({ stored: null, selectedKind: 'main', rows: [goalThread, plainThread] }), 'main');
  assert.equal(resolveSidebarTabKind({ stored: null, selectedKind: 'ordinary', rows: [goalThread, plainThread] }), 'ordinary');
  assert.equal(resolveSidebarTabKind({ stored: null, mainDraftActive: true, selectedKind: null, rows: [plainThread] }), 'main');
  assert.equal(resolveSidebarTabKind({ stored: 'ordinary', selectedKind: 'main', rows: [goalThread] }), 'ordinary');
  assert.equal(resolveSidebarTabKind({ stored: 'main', selectedKind: 'ordinary', rows: [plainThread] }), 'main');
  assert.equal(resolveSidebarTabKind({ stored: null, selectedKind: null, rows: [] }), 'main');
  assert.equal(initialDraftMain({ demo: false, showcase: false, hasStartThreadOrDraft: false, hash: '', storedKind: null }), true);
  assert.equal(initialDraftMain({ demo: false, showcase: false, hasStartThreadOrDraft: false, hash: '', storedKind: 'main' }), true);
  assert.equal(initialDraftMain({ demo: false, showcase: false, hasStartThreadOrDraft: false, hash: '', storedKind: 'ordinary' }), false);
  assert.equal(initialDraftMain({ demo: false, showcase: false, hasStartThreadOrDraft: false, hash: '#/thread/t2', storedKind: null }), false);
  assert.equal(initialDraftMain({ demo: false, showcase: false, hasStartThreadOrDraft: true, hash: '', storedKind: null }), false);
  assert.equal(initialDraftMain({ demo: true, showcase: false, hasStartThreadOrDraft: false, hash: '', storedKind: null }), false);
  assert.equal(initialDraftMain({ demo: false, showcase: true, hasStartThreadOrDraft: false, hash: '', storedKind: null }), false);
});

test('a collaboration keeps only its active lead as a top-level row; retired leads and members stay out', () => {
  const coord = (rootId: string, retired = false) => ({ rootId, children: 1, paused: false, ...(retired ? { retired: true } : {}) });
  const a = thread('lead-a', { coordination: coord('lead-c', true) });
  const b = thread('lead-b', { coordination: coord('lead-c', true), forkedFrom: a.id });
  const c = thread('lead-c', { coordination: coord('lead-c'), forkedFrom: b.id });
  const member = thread('member', { coordination: coord('lead-c') });
  const oldMember = thread('old-member', { coordination: coord('lead-c', true) });
  const rows = ownRows([a, b, c, member, oldMember]);
  assert.deepEqual(ids(rows), [c.id]);
  const merged = buildMerged([{ hostId: null, threads: [a, b, c, member, oldMember] } as HostSource], '', new Date('2030-01-02'), null);
  assert.deepEqual(merged.groups.flatMap((g) => g.items.map((i) => i.thread.id)), [c.id]);
});

test('grouped forks fold under their root while orphan forks stay visible at top level', () => {
  const root = thread('root-1', { createdAt: '2026-11-23T01:00:00Z', updatedAt: '2026-11-23T01:00:00Z' });
  const forkA = thread('fork-a', { forkGroup: root.id, forkKind: 'fork', forkTag: '分析 one page', updatedAt: '2026-11-23T03:00:00Z' });
  const forkB = thread('fork-b', { forkGroup: root.id, forkKind: 'handoff', forkTag: '写代码', updatedAt: '2026-11-23T04:00:00Z' });
  const orphanFork = thread('orphan', { forkGroup: 'archived-root', forkTag: '独立保留' });

  const all = [root, forkA, forkB, orphanFork];
  assert.deepEqual(new Set(ids(ownRows(all))), new Set([root.id, orphanFork.id]));

  const map = forkGroupsByRoot(all);
  const items = map.get(root.id) ?? [];
  assert.equal(items.length, 2);
  assert.deepEqual(items.map((i) => i.thread.id), [forkB.id, forkA.id]);
});

test('locateThreadInSidebar finds direct threads, forked branches, team members, and done threads', () => {
  const pinned = thread('pin-1', { pinned: true });
  const inSection = thread('sec-1', { sectionId: 's1' });
  const projectLead = thread('proj-lead', { cwd: '/work/alpha', cwdReal: '/work/alpha' });
  const projectFork = thread('proj-fork', { cwd: '/work/alpha', cwdReal: '/work/alpha', forkGroup: projectLead.id, forkKind: 'handoff' });
  const projectMember = thread('proj-member', { cwd: '/work/alpha', cwdReal: '/work/alpha' });
  const scratchThread = thread('scratch-1', { scratch: true, cwd: '/data/scratch/1' });
  const doneLead = thread('done-1', { doneAt: '2026-11-30T00:00:00Z' });
  const doneFork = thread('done-fork', { forkGroup: doneLead.id, forkKind: 'fork' });

  const model = buildSidebar(
    [pinned, inSection, projectLead, scratchThread, doneLead],
    sections,
    '',
  );
  const forks = forkGroupsByRoot([projectLead, projectFork, doneLead, doneFork]);
  const members = new Map<string, Thread[]>([[projectLead.id, [projectMember]]]);

  assert.deepEqual(locateThreadInSidebar(model, pinned.id, members, forks), { groupKey: 'pinned', parallelParentId: null, inDone: false });
  assert.deepEqual(locateThreadInSidebar(model, inSection.id, members, forks), { groupKey: 'section:s1', parallelParentId: null, inDone: false });
  assert.deepEqual(locateThreadInSidebar(model, projectLead.id, members, forks), { groupKey: 'project:/work/alpha', parallelParentId: null, inDone: false });
  assert.deepEqual(locateThreadInSidebar(model, projectFork.id, members, forks), { groupKey: 'project:/work/alpha', parallelParentId: projectLead.id, inDone: false });
  assert.deepEqual(locateThreadInSidebar(model, projectMember.id, members, forks), { groupKey: 'project:/work/alpha', parallelParentId: projectLead.id, inDone: false });
  assert.deepEqual(locateThreadInSidebar(model, scratchThread.id, members, forks), { groupKey: 'scratch', parallelParentId: null, inDone: false });
  assert.deepEqual(locateThreadInSidebar(model, doneLead.id, members, forks), { groupKey: null, parallelParentId: null, inDone: true });
  assert.deepEqual(locateThreadInSidebar(model, doneFork.id, members, forks), { groupKey: null, parallelParentId: doneLead.id, inDone: true });
  assert.equal(locateThreadInSidebar(model, 'missing', members, forks), null);
  assert.equal(locateThreadInSidebar(model, null, members, forks), null);
});

test('workspace chips rank real projects first and fold noise folders to the end', () => {
  const rows = [
    thread('a', { cwd: '/home/me/code/loopx', updatedAt: '2026-01-01T09:00:00Z' }),
    thread('b', { cwd: '/home/me/code/task-todo_f3d850c78ada2d3f', updatedAt: '2026-01-01T10:00:00Z' }),
    thread('c', { cwd: '/home/me/.claude', updatedAt: '2026-01-01T11:00:00Z' }),
    thread('d', { cwd: '/tmp', updatedAt: '2026-01-01T12:00:00Z' }),
    thread('e', { cwd: '/home/me/code/web-app', status: 'running', updatedAt: '2026-01-01T08:00:00Z' }),
    thread('f', { cwd: '/home/me/code/6ee4a469cd4e91053847f5d3', updatedAt: '2026-01-01T13:00:00Z' }),
    thread('g', { cwd: '/home/me/code/api-service', waiting: true, updatedAt: '2026-01-01T07:00:00Z' }),
    thread('h', { cwd: '/home/me/code/core-sdk', external: { agent: 'claude', sessionId: 's1', cwd: '/home/me/code/core-sdk', title: 'ext', updatedAt: '2026-01-01T00:00:00Z' } as ExternalSession }),
  ];
  const chips = buildWorkspaceChips(rows, { label: (cwd) => folderName(cwd) });
  const keys = chips.map((c) => c.key);
  assert.deepEqual(keys.slice(0, 4), ['/home/me/code/api-service', '/home/me/code/web-app', '/home/me/code/loopx', '/home/me/code/core-sdk'], 'waiting > running > native thread > plain external');
  assert.equal(chips.find((c) => c.key === '/home/me/code/api-service')?.waiting, true);
  assert.equal(chips.find((c) => c.key === '/home/me/code/web-app')?.running, true);
  for (const noise of ['/home/me/code/task-todo_f3d850c78ada2d3f', '/home/me/.claude', '/tmp', '/home/me/code/6ee4a469cd4e91053847f5d3']) {
    assert.equal(chips.find((c) => c.key === noise)?.primary, false, `${noise} is secondary`);
  }
  assert.ok(keys.slice(4).every((k) => !chips.find((c) => c.key === k)!.primary), 'secondary folders follow every primary');
  assert.equal(isSecondaryWorkspace('/home/me/personal', '/home/me/personal'), false, 'the personal directory is always a real workspace');
});

test('the workspace row shows only the few primary chips that fit and keeps the active filter on screen', () => {
  const chips: WorkspaceChip[] = [
    { key: '/a', label: 'a', primary: true, waiting: false, running: false, count: 5, latest: '' },
    { key: '/b', label: 'b', primary: true, waiting: false, running: false, count: 4, latest: '' },
    { key: '/c', label: 'c', primary: true, waiting: false, running: false, count: 3, latest: '' },
    { key: '/d', label: 'd', primary: true, waiting: false, running: false, count: 2, latest: '' },
    { key: '/tmp', label: 'tmp', primary: false, waiting: false, running: false, count: 1, latest: '' },
  ];
  assert.deepEqual(visibleWorkspaceChips(chips, null, 2).map((c) => c.key), ['/a', '/b']);
  assert.deepEqual(visibleWorkspaceChips(chips, null, 3).map((c) => c.key), ['/a', '/b', '/c']);
  assert.deepEqual(visibleWorkspaceChips(chips, '/d', 2).map((c) => c.key), ['/d', '/a'], 'a folder picked from the menu takes a visible slot');
  assert.deepEqual(visibleWorkspaceChips(chips, '/tmp', 2).map((c) => c.key), ['/tmp', '/a'], 'even a secondary folder stays visible while it is the filter');
  assert.deepEqual(visibleWorkspaceChips(chips, '/b', 2).map((c) => c.key), ['/a', '/b'], 'an already visible folder is not moved');
  assert.deepEqual(visibleWorkspaceChips([], null, 2), []);
  // Selecting a secondary folder must not drop the only primary folder.
  assert.deepEqual(visibleWorkspaceChips([chips[0]!, chips[4]!], '/tmp', 2).map((c) => c.key), ['/tmp', '/a']);

  // layoutWorkspaceStrip counts only hidden real projects in moreCount while keeping secondary folders reachable.
  const laid = layoutWorkspaceStrip(chips, null, 2);
  assert.deepEqual(laid.visible.map((c) => c.key), ['/a', '/b']);
  assert.deepEqual(laid.hiddenPrimary.map((c) => c.key), ['/c', '/d']);
  assert.deepEqual(laid.secondary.map((c) => c.key), ['/tmp']);
  assert.equal(laid.moreCount, 2, 'noise folder does not inflate +N');
  assert.equal(laid.hasMore, true);

  const onlySecondaryHidden = layoutWorkspaceStrip([chips[0]!, chips[1]!, chips[4]!], null, 2);
  assert.equal(onlySecondaryHidden.moreCount, 0);
  assert.equal(onlySecondaryHidden.hasMore, true, 'secondary folder remains reachable via overflow trigger');

  assert.equal(savedKindFilter('main'), 'main');
  assert.equal(savedKindFilter('ordinary'), 'ordinary');
  assert.equal(savedKindFilter('all'), null, 'legacy all filter returns null for resolveSidebarTabKind');
  assert.equal(savedKindFilter(null), null);
});

test('workspace chips that share a folder name say the shortest tail that tells them apart', () => {
  const rows = [
    thread('a', { cwd: '/home/me/code/loopx', updatedAt: '2026-01-01T09:00:00Z' }),
    thread('b', { cwd: '/home/me/workspace/loopx', updatedAt: '2026-01-01T10:00:00Z' }),
    thread('c', { cwd: '/home/me/code/web-app', updatedAt: '2026-01-01T11:00:00Z' }),
    thread('d', { cwd: '/data00/me/code/loopx', updatedAt: '2026-01-01T12:00:00Z' }),
    thread('e', { cwd: '/elsewhere/x/y/code/loopx', updatedAt: '2026-01-01T13:00:00Z' }),
  ];
  const chips = buildWorkspaceChips(rows, { label: (cwd) => folderName(cwd) });
  const byKey = Object.fromEntries(chips.map((c) => [c.key, c.label]));
  assert.equal(byKey['/home/me/workspace/loopx'], 'workspace/loopx', 'a parent no rival shares is shown');
  assert.equal(byKey['/home/me/code/loopx'], 'home/me/code/loopx', 'as many steps as it takes, up to three');
  assert.equal(byKey['/data00/me/code/loopx'], 'data00/me/code/loopx');
  assert.equal(byKey['/elsewhere/x/y/code/loopx'], 'y/code/loopx');
  assert.equal(byKey['/home/me/code/web-app'], 'web-app', 'a unique name stays bare');
  assert.equal(isSecondaryWorkspace('/home/me/code/web-kit/.worktrees/1cef0d56'), true, 'a hidden segment anywhere on the path marks a worktree folder');
  assert.equal(isSecondaryWorkspace('/home/me/code/33706522'), true, 'short hash-named folders are noise too');
  assert.equal(isSecondaryWorkspace('/home/me/code/loopx'), false);
  // The same folder reached through a symlink and its real path is one chip, keyed by the real path.
  const linked = [
    thread('l1', { cwd: '/home/me/code/loopx', cwdReal: '/data00/me/code/loopx', updatedAt: '2026-01-01T09:00:00Z' }),
    thread('l2', { cwd: '/data00/me/code/loopx', cwdReal: '/data00/me/code/loopx', updatedAt: '2026-01-01T10:00:00Z' }),
  ];
  const folded = buildWorkspaceChips(linked, { label: (cwd) => folderName(cwd) });
  assert.equal(folded.length, 1, 'two spellings of one folder fold into one chip');
  assert.equal(folded[0]!.key, '/data00/me/code/loopx');
  assert.equal(folded[0]!.label, 'loopx', 'a lone folder keeps its bare name');
  assert.equal(folded[0]!.count, 2);
});

test('nested fork branches bubble urgency, activity time, done-parent rescue, peek slicing, and merged host folding', () => {
  const now = new Date('2026-03-10T15:00:00Z');
  const root = thread('root-1', { title: 'Root topic', updatedAt: '2026-03-01T10:00:00Z', doneAt: '2026-03-02T10:00:00Z' });
  const quietFork = thread('fork-quiet', { title: 'Old branch', forkGroup: 'root-1', forkKind: 'handoff', updatedAt: '2026-03-03T10:00:00Z' });
  const waitingFork = thread('fork-wait', { title: 'Needs decision branch', forkGroup: 'root-1', forkKind: 'handoff', waiting: true, updatedAt: '2026-03-10T14:00:00Z' });
  const runningFork = thread('fork-run', { title: 'Running branch', forkGroup: 'root-1', forkKind: 'fork', status: 'running', updatedAt: '2026-03-10T13:00:00Z' });
  const doneFork = thread('fork-done', { title: 'Finished branch', forkGroup: 'root-1', forkKind: 'ask', doneAt: '2026-03-05T10:00:00Z', updatedAt: '2026-03-05T10:00:00Z' });
  const all = [root, quietFork, waitingFork, runningFork, doneFork];
  const forks = forkGroupsByRoot(all);

  // Activity bubbles the done parent out of done into priority when an active branch waits on the user.
  const activity = buildActivity([root], '', now, null, { forks });
  assert.equal(activity.done.length, 0);
  assert.deepEqual(activity.groups[0]?.key, 'priority');
  assert.deepEqual(ids(activity.groups[0]!.threads), ['root-1']);
  assert.equal(sidebarAttentionCount([root], null, { forks }), 1);

  // Search matches child branch titles too.
  const found = buildActivity([root], 'decision', now, null, { forks });
  assert.equal(found.count, 1);

  // Status partition bubbles a parent with a waiting or running fork.
  const partitioned = partitionSidebarStatusGroups([root], { selectedId: null, forks });
  assert.deepEqual(ids(partitioned.need), ['root-1']);

  // Peek slicing keeps hot branches (waiting / running / selected) and counts quiet branches.
  const forkItems = forks.get('root-1')!;
  const peeked = sliceParallelBranches(forkItems, [], null, true);
  assert.deepEqual(peeked.forks.map((f) => f.thread.id), ['fork-wait', 'fork-run']);
  assert.equal(peeked.hiddenCount, 2);
  assert.equal(isHotFork(waitingFork, null), true);
  assert.equal(isHotFork(quietFork, null), false);
  assert.equal(isHotFork(quietFork, 'fork-quiet'), true);
  assert.ok(compareBranches(waitingFork, runningFork, null) < 0);

  // Full slice orders urgent first, undone before done, newest first.
  const full = sliceParallelBranches(forkItems, [], null, false);
  assert.deepEqual(full.forks.map((f) => f.thread.id), ['fork-wait', 'fork-run', 'fork-quiet', 'fork-done']);
  assert.equal(full.hiddenCount, 0);

  // Merged list folds grouped forks and collaboration team members across machines.
  const remoteLead = thread('remote-lead', { title: 'Remote topic', updatedAt: '2026-03-09T10:00:00Z' });
  const remoteMember = thread('remote-member', {
    title: 'Remote teammate',
    waiting: true,
    updatedAt: '2026-03-10T14:30:00Z',
    coordination: { rootId: 'remote-lead', children: 0, paused: false, doing: 'Running check', retired: false },
  });
  const remoteFork = thread('remote-fork', { title: 'Remote handoff', forkGroup: 'remote-lead', forkKind: 'handoff', updatedAt: '2026-03-10T12:00:00Z' });
  const merged = buildMerged(
    [
      { hostId: null, label: 'local', state: 'live', at: '2026-03-10T15:00:00Z', threads: all },
      { hostId: 'gpu', label: 'GPU', state: 'live', at: '2026-03-10T15:00:00Z', threads: [remoteLead, remoteMember, remoteFork] },
    ],
    '',
    now,
    null,
  );
  assert.equal(merged.count, 2, 'only root topics appear as top-level rows across hosts');
  assert.deepEqual(teamMembersByRoot([remoteLead, remoteMember]).get('remote-lead')?.map((m) => m.id), ['remote-member']);
  assert.deepEqual(merged.groups[0]?.key, 'priority');
  assert.deepEqual(merged.groups[0]?.items.map((item) => item.thread.id), ['remote-lead', 'root-1']);
});

test('loop groups coalesce typed bindings across workspaces but never across hosts, missing bindings, or equal titles', () => {
  const loop = (id: string, goalId: string, hostId: string | null = null, missing = false) => ({
    thread: thread(id, { cwd: 'ws-' + id, loopxInfo: { goalId, goalTitle: 'Example', missing, basis: 'core', source: 'binding' } }),
    hostId,
  });
  const groups = groupLoopsByGoal([loop('a', 'one'), loop('b', 'two'), loop('c', 'one'), loop('d', 'one', 'other'),
    loop('e', 'one', null, true), { thread: thread('plain'), hostId: null }]);
  assert.deepEqual(groups.map(g => g.items.map(item => item.thread.id)), [['a','c'],['b'],['d'],['e']]);
  assert.equal(new Set(groups.map(g => g.key)).size, 4);
  assert.notEqual(groups[0]?.title, groups[1]?.title);
  const live = groupLoopsByGoal([loop('a', 'one'), loop('e', 'one', null, true)], [{ goalId: 'one', title: 'Current' }]);
  assert.deepEqual(live.map(g => [g.available, g.title]), [[true, 'Current'], [false, 'Example']]);
  const early = groupLoopsByGoal([loop('a', 'one'), loop('d', 'one', 'other'), loop('e', 'one', null, true)],
    [], new Map([['one', 'Drafts']]));
  assert.deepEqual(early.map(g => [g.hasOriginals, g.available]), [[true, false], [false, false], [false, false]]);
});

test('loop groups disambiguate cleaned titles without editing the suffix or appending a repeated id', () => {
  const goals = [
    { goalId: 'one', title: '[P1] Advance the goal: /workspace/report/SPEC.md' },
    { goalId: 'two', title: 'C:\\Samples\\draft\\SPEC.md' },
    { goalId: 'three', title: 'three' }, { goalId: 'four', title: 'three' },
  ];
  const groups = groupLoopsByGoal(goals.map(({ goalId }) => ({
    hostId: null, thread: thread(goalId, { loopxInfo: { goalId, goalTitle: 'Legacy', basis: 'core', source: 'binding' } }),
  })), goals);
  assert.deepEqual(groups.map(g => g.title), ['SPEC.md · one', 'SPEC.md · two', 'three', 'three · four']);
  assert.deepEqual(groups.map(g => g.editableTitle), ['SPEC.md', 'SPEC.md', 'three', 'three']);
});

test('partitionLoopGoalGroups folds explicitly stopped Goals away from active and unknown Goals', () => {
  const loop = (id: string, goalId: string, missing = false) => ({
    hostId: null,
    thread: thread(id, { loopxInfo: { goalId, goalTitle: goalId, missing, basis: 'core', source: 'binding' } }),
  });
  const groups = groupLoopsByGoal(
    [loop('t-stopped', 'g-stopped'), loop('t-active', 'g-active'), loop('t-unknown', 'g-unknown'), loop('t-missing', 'g-stopped', true)],
    [{ goalId: 'g-stopped', title: 'Stopped Goal' }, { goalId: 'g-active', title: 'Active Goal' }],
  );
  const partitioned = partitionLoopGoalGroups(groups, new Set(['g-stopped']));
  assert.deepEqual(partitioned.active.map(g => g.goalId), ['g-active', 'g-unknown', 'g-stopped']);
  assert.deepEqual(partitioned.active.map(g => g.available), [true, false, false], 'unavailable or missing-binding Goals are never folded as stopped');
  assert.deepEqual(partitioned.stopped.map(g => g.goalId), ['g-stopped']);
  assert.equal(partitioned.stopped[0]?.available, true);
});

test('missing conversations keep their own Goal instance when an ID is reused', () => {
  const goalId = 'river';
  const item = (id: string, goalInstanceId: string | null, goalTitle: string, missing = true) => ({
    hostId: null,
    thread: thread(id, {
      loopx: { goalId, goalTitle, goalAgentId: 'codex', managedAgentId: null, goalInstanceId, goalMissing: missing,
        workspace: '/work/code', permission: 'workspace_auto', basis: 'workbench' },
    }),
  });
  const first = item('a', 'first', 'Willow');
  const second = item('b', 'second', 'Reeds');
  const third = item('c', 'first', 'Willow');
  const directory = [{ goalId, title: 'Current' }];
  const originals = new Map([[goalId, 'Inbox']]);
  for (const order of [[first, second, third], [second, first, third]]) {
    const groups = groupLoopsByGoal([...order, item('live', 'third', 'Draft', false)], directory, originals);
    assert.equal(groups.length, 3);
    assert.deepEqual(Object.fromEntries(groups.map(g => [g.title, {
      available: g.available, originals: g.hasOriginals, threads: g.items.map(i => i.thread.id),
    }])), {
      Current: { available: true, originals: true, threads: ['live'] },
      Reeds: { available: false, originals: false, threads: ['b'] },
      Willow: { available: false, originals: false, threads: ['a', 'c'] },
    });
  }
  // A saved chat and a replacement can have both the same display name and the same ID.
  for (const title of ['Willow', goalId]) {
    const saved = item('old', 'first', title);
    const live = item('live', 'second', title, false);
    for (const rows of [[saved, live], [live, saved], [saved]]) {
      const groups = groupLoopsByGoal(rows, [{ goalId, title }], originals);
      const prior = groups.find(g => g.isolated)!;
      const current = groups.find(g => !g.isolated)!;
      assert.notEqual(prior.title, current.title);
      assert.equal(current.title, title);
      assert.ok(prior.title.endsWith(title));
      assert.equal(prior.editableTitle, title);
      assert.equal(current.editableTitle, title);
      assert.equal(prior.available, false);
      assert.equal(current.hasOriginals, true);
    }
  }
  const unknown = groupLoopsByGoal([item('first', null, 'Willow'), item('y', null, 'Willow'), first]);
  assert.equal(unknown.length, 3, 'neither a title nor an absent instance proves a shared historical binding');
});

test('missing Goal rows ignore replacement attention without losing their own waiting state', () => {
  const goalId = 'river';
  const current = thread('current', {
    loopxInfo: { goalId, goalTitle: 'Replacement', basis: 'workbench', source: 'binding' },
    loopx: { goalId, goalAgentId: 'codex', managedAgentId: null, goalInstanceId: 'old', workspace: '/work/code', permission: 'workspace_auto', basis: 'workbench' },
  });
  const opts = { selectedId: null, needsYouGoals: new Set([goalId]), label: (cwd: string) => cwd };
  for (const stale of [
    { ...current, loopx: { ...current.loopx!, goalMissing: true } },
    { ...current, loopxInfo: { ...current.loopxInfo!, missing: true, goalTitle: 'Historical' } },
  ]) {
    for (const [row, expected] of [[stale, false], [{ ...stale, waiting: true }, true], [current, true]] as const) {
      assert.equal(buildWorkspaceChips([row], opts)[0]?.waiting, expected);
      assert.equal(partitionSidebarStatusGroups([row], opts).need.length, Number(expected));
    }
    const [group] = groupLoopsByGoal([{ thread: stale, hostId: null }], [{ goalId, title: 'Replacement' }]);
    assert.equal(group!.title, stale.loopxInfo?.missing ? 'Historical' : goalId);
  }
});

test('classifySidebarSession distinguishes Managed, Attached, and Ordinary strictly from authoritative binding/runtime data', () => {
  // Negative case: titles naming Managed/Attached/LoopX never promote an ordinary thread without authoritative binding.
  const fakeManagedTitle = thread('ordinary-fake-title', {
    title: '[已托管] Managed LoopX 重构任务',
    status: 'running',
  });
  const ordRun = classifySidebarSession(fakeManagedTitle, { isRunning: true });
  assert.equal(ordRun.mode, 'ordinary');
  assert.equal(ordRun.stateTone, 'running');
  assert.equal(ordRun.bindingStatus, 'ordinary');

  // Attached thread without Managed pill stays Attached (never demoted to Ordinary), both idle and running.
  const attachedCore = thread('attached-core', {
    title: 'Synthetic Platform Refactor',
    loopxInfo: { goalId: 'g-1', goalTitle: 'Goal 1', basis: 'core', source: 'codex-app' },
    loopx: {
      goalId: 'g-1', goalAgentId: 'codex', managedAgentId: null, goalInstanceId: 'inst-1',
      workspace: '/work/code', permission: 'workspace_auto', basis: 'core', attachedAgentId: 'agent-a',
    },
  });
  const attIdle = classifySidebarSession(attachedCore);
  assert.equal(attIdle.mode, 'attached');
  assert.equal(attIdle.stateTone, 'idle');
  assert.equal(attIdle.bindingStatus, 'attached_core');
  const attRunning = classifySidebarSession(attachedCore, { isRunning: true });
  assert.equal(attRunning.mode, 'attached', 'running never overwrites attached mode');
  assert.equal(attRunning.stateTone, 'running');

  // Managed confirmed launch: bound vs unverified receiver, auto-continue only when active+idle+canContinue+online.
  const managedLaunch = thread('managed-launch', {
    loopxInfo: { goalId: 'g-1', goalTitle: 'Goal 1', basis: 'workbench', source: 'launch' },
    loopx: {
      goalId: 'g-1', goalAgentId: 'codex', managedAgentId: 'writer', goalInstanceId: 'inst-1',
      workspace: '/work/code', permission: 'workspace_auto', basis: 'workbench',
      managedLaunch: { sessionId: 'sess-1', confirmed: true },
    },
  });
  const mUnverified = classifySidebarSession(managedLaunch);
  assert.equal(mUnverified.mode, 'managed');
  assert.equal(mUnverified.bindingStatus, 'managed_receiver_unverified');
  assert.equal(mUnverified.stateTone, 'idle');

  const mAuto = classifySidebarSession(managedLaunch, {
    receiver: { goalId: 'g-1', continueGoal: true, activeTurnId: null },
    canContinue: true,
  });
  assert.equal(mAuto.mode, 'managed');
  assert.equal(mAuto.bindingStatus, 'managed_bound');
  assert.equal(mAuto.autoContinue, true);
  assert.equal(mAuto.stateTone, 'autocontinue');

  const live = { receiver: { goalId: 'g-1', continueGoal: true, activeTurnId: 'turn' }, canContinue: true };
  assert.equal(classifySidebarSession(managedLaunch, live).stateTone, 'running');
  assert.equal(classifySidebarSession(managedLaunch, { ...live, isRunning: true, offline: true }).stateTone, 'idle');
  const mismatch = classifySidebarSession(managedLaunch, { ...live, receiver: { ...live.receiver, goalId: 'other' } });
  assert.equal(mismatch.bindingStatus, 'managed_receiver_unverified');
  assert.equal(mismatch.stateTone, 'idle');
  for (const stale of [
    { ...managedLaunch, loopx: { ...managedLaunch.loopx!, goalMissing: true } },
    { ...managedLaunch, loopxInfo: { ...managedLaunch.loopxInfo!, missing: true } },
  ]) {
    const groups = groupLoopsByGoal(
      [{ thread: stale, hostId: null }, { thread: managedLaunch, hostId: null }],
      [{ goalId: 'g-1', title: 'Current' }], new Map([['g-1', 'Originals']]),
    );
    assert.deepEqual(groups.map(g => [g.available, g.hasOriginals, g.items.length]), [[false, false, 1], [true, true, 1]]);
    const result = classifySidebarSession(stale, { receiver: { goalId: 'g-1', continueGoal: true }, canContinue: true });
    assert.equal(result.bindingStatus, 'goal_missing');
    assert.equal(result.mode, 'attached');
    assert.equal(result.managed, false);
    assert.equal(result.autoContinue, false);
    assert.equal(result.stateTone, 'idle');
  }

  // Offline or paused Goal suppresses auto-continue without dropping Managed mode.
  assert.equal(classifySidebarSession(managedLaunch, {
    receiver: { goalId: 'g-1', continueGoal: true, activeTurnId: null },
    canContinue: false,
  }).stateTone, 'idle');
  assert.equal(classifySidebarSession(managedLaunch, {
    receiver: { goalId: 'g-1', continueGoal: true, activeTurnId: null },
    canContinue: true,
    offline: true,
  }).stateTone, 'idle');

  // Strict execution tone precedence: waiting > error > running > autocontinue > idle.
  assert.equal(classifySidebarSession(managedLaunch, {
    receiver: { goalId: 'g-1', continueGoal: true, activeTurnId: 'turn-1' },
    canContinue: true, isRunning: true, isError: true, isWaiting: true,
  }).stateTone, 'waiting');
  assert.equal(classifySidebarSession(managedLaunch, {
    receiver: { goalId: 'g-1', continueGoal: true, activeTurnId: 'turn-1' },
    canContinue: true, isRunning: true, isError: true,
  }).stateTone, 'error');
  assert.equal(classifySidebarSession(managedLaunch, {
    receiver: { goalId: 'g-1', continueGoal: true, activeTurnId: 'turn-1' },
    canContinue: true, isRunning: true,
  }).stateTone, 'running');

  // Incomplete/unconfirmed/unverified/detached/missing bindings remain explicit and never falsified.
  const handoffIncomplete = thread('handoff-inc', {
    loopx: {
      goalId: 'g-1', goalAgentId: 'codex', managedAgentId: null, goalInstanceId: 'inst-1',
      workspace: '/work/code', permission: 'workspace_auto', basis: 'workbench',
      handoff: { phase: 'activating', source: { goalId: 'g-1', agentId: 'writer', goalInstanceId: 'inst-1' }, model: 'm', effort: 'low' },
    },
  });
  const inc = classifySidebarSession(handoffIncomplete);
  assert.equal(inc.mode, 'attached');
  assert.equal(inc.handoffIncomplete, true);
  assert.equal(inc.bindingStatus, 'handoff_incomplete');

  const unconfirmedLaunch = thread('launch-unconf', {
    loopx: {
      goalId: 'g-1', goalAgentId: 'codex', managedAgentId: 'writer', goalInstanceId: 'inst-1',
      workspace: '/work/code', permission: 'workspace_auto', basis: 'workbench',
      managedLaunch: { sessionId: 'sess-pending', confirmed: false },
    },
  });
  assert.equal(classifySidebarSession(unconfirmedLaunch).mode, 'attached');
  assert.equal(classifySidebarSession(unconfirmedLaunch).bindingStatus, 'launch_unconfirmed');

  const missingGoal = thread('missing-goal', {
    loopxInfo: { goalId: 'g-gone', goalTitle: 'Gone', missing: true, basis: 'core', source: 'binding' },
  });
  assert.equal(classifySidebarSession(missingGoal).mode, 'attached');
  assert.equal(classifySidebarSession(missingGoal).bindingStatus, 'goal_missing');
  assert.equal(classifySidebarSession(missingGoal).goalMissing, true);

  const contentBasis = thread('content-basis', {
    loopxInfo: { goalId: 'g-2', goalTitle: 'Guessed', basis: 'content', source: 'scan' },
  });
  assert.equal(classifySidebarSession(contentBasis).mode, 'attached');
  assert.equal(classifySidebarSession(contentBasis).bindingStatus, 'attached_unverified');

  const detached = thread('detached-thread', {
    loopx: {
      goalId: 'g-1', goalAgentId: 'codex', managedAgentId: null, goalInstanceId: 'inst-1',
      workspace: '/work/code', permission: 'workspace_auto', basis: 'core',
      nativeHistory: true, attachedAgentId: null,
    },
  });
  assert.equal(classifySidebarSession(detached).mode, 'attached');
  assert.equal(classifySidebarSession(detached).bindingStatus, 'attached_detached');

  // External session classification: external loop is attached, external ordinary is ordinary.
  const extAttached = externalThreadRow({
    agent: 'codex', sessionId: 's-ext-1', cwd: '/work/code', title: 'External attached',
    updatedAt: '2026-01-01T00:00:00Z', loopx: { goalId: 'g-1', goalTitle: 'Goal 1', basis: 'core', source: 'binding' },
  });
  assert.equal(classifySidebarSession(extAttached, { isRunning: true }).mode, 'attached');
  assert.equal(classifySidebarSession(extAttached, { isRunning: true }).stateTone, 'running');
  const extOrdinary = externalThreadRow({
    agent: 'codex', sessionId: 's-ext-2', cwd: '/work/code', title: 'External plain',
    updatedAt: '2026-01-01T00:00:00Z',
  });
  assert.equal(classifySidebarSession(extOrdinary).mode, 'ordinary');

  // Core-discovered managed originals.
  assert.equal(classifySidebarOriginal({ activeTurnId: 't1', continueGoal: true }, { canContinue: true }).stateTone, 'running');
  assert.equal(classifySidebarOriginal({ activeTurnId: null, continueGoal: true }, { canContinue: true }).stateTone, 'autocontinue');
  assert.equal(classifySidebarOriginal({ activeTurnId: null, continueGoal: true }, { canContinue: false }).stateTone, 'idle');
  assert.equal(classifySidebarOriginal({ activeTurnId: null, status: 'failed' }, { canContinue: true }).stateTone, 'error');
});

test('unverified reloaded rows keep local activity without borrowing same-ID Goal controls', async () => {
  const { sidebarReceiver } = await import('../src/loopx/use-managed-sidebar.js');
  const goalId = 'river';
  const row = thread('old', {
    loopxInfo: { goalId, goalTitle: 'Willow', basis: 'workbench', source: 'launch', instanceUnverified: true },
    loopx: { goalId, goalTitle: 'Willow', goalAgentId: 'codex', managedAgentId: 'writer', goalInstanceId: 'old',
      workspace: '/work/code', permission: 'workspace_auto', basis: 'workbench', managedLaunch: { sessionId: 'a', confirmed: true } },
  });
  const current = { ...row, id: 'new', loopx: { ...row.loopx!, goalInstanceId: 'new' }, loopxInfo: null };
  const groups = groupLoopsByGoal([row, current].map(thread => ({ thread, hostId: null })),
    [{ goalId, title: 'Renewal' }], new Map([[goalId, 'Inbox']]));
  assert.deepEqual(groups.map(g => [g.title, g.available, g.hasOriginals]), [['Willow', false, false], ['Renewal', true, true]]);
  const opts = { selectedId: null, needsYouGoals: new Set([goalId]), label: (cwd: string) => cwd };
  assert.deepEqual(partitionSidebarStatusGroups([row, current], opts).need, [current]);
  assert.equal(buildWorkspaceChips([row], opts)[0]?.waiting, false);
  assert.equal(buildWorkspaceChips([{ ...row, waiting: true }], opts)[0]?.waiting, true);
  const runtime = { receiver: { goalId, continueGoal: true }, canContinue: true };
  assert.equal(classifySidebarSession(row, runtime).bindingStatus, 'attached_unverified');
  assert.equal(classifySidebarSession(row, runtime).autoContinue, false);
  assert.equal(sidebarReceiver(row), undefined);
  const restored = { ...row, loopxInfo: { ...row.loopxInfo!, instanceUnverified: undefined } };
  assert.equal(sidebarReceiver(restored)?.instance, 'old');
  assert.equal(classifySidebarSession(restored, runtime).autoContinue, true);
});

test('sidebar activity requires a current receiver even when a directory refresh stalls', async () => {
  const { verifiedSidebarReceiver } = await import('../src/loopx/use-managed-sidebar.js');
  const binding = { goalId: 'river', goalTitle: 'Willow', goalAgentId: 'codex', managedAgentId: 'writer',
    goalInstanceId: 'old', workspace: '/work/code', permission: 'workspace_auto', basis: 'workbench',
    managedLaunch: { sessionId: 'a', confirmed: true } } satisfies NonNullable<Thread['loopx']>;
  const cached = { sessionId: 'a', agentId: 'writer', instance: 'old', goalId: 'river', updatedAt: null, continueGoal: true };
  const sessions = new Map([['a', cached]]);
  const current = thread('linked', { loopx: binding });
  assert.equal(verifiedSidebarReceiver(current, sessions), cached);
  for (const patch of [{ goalMissing: true }, { goalInstanceId: 'new' }, { managedAgentId: 'editor' },
    { goalId: 'lake' }, { managedLaunch: { sessionId: 'a', confirmed: false } }]) {
    assert.equal(verifiedSidebarReceiver({ ...current, loopx: { ...binding, ...patch } }, sessions), undefined);
  }
  for (const state of [{ missing: true }, { instanceUnverified: true }]) {
    assert.equal(verifiedSidebarReceiver({ ...current, loopxInfo: {
      goalId: 'river', goalTitle: 'Willow', basis: 'workbench', source: 'launch', ...state,
    } }, sessions), undefined);
  }
  assert.equal(verifiedSidebarReceiver(current, sessions), cached);
});

test('a Goal directory and its threads can change instances in either order', async () => {
  const { parseLoopxStatus } = await import('../src/loopx/status.js');
  const { alignSidebarThreads, sidebarReceiver, stabilizeSidebarGoals } = await import('../src/loopx/use-managed-sidebar.js');
  const directory = (instance: string | undefined, title: string) => parseLoopxStatus({
    run_history: { goals: [{ id: 'river', goal_instance_id: instance, display_name: title }] },
  }).goals;
  const pinned = (instance: string, title: string) => thread(instance, {
    loopx: { goalId: 'river', goalTitle: title, goalAgentId: 'codex', managedAgentId: 'writer',
      goalInstanceId: instance, workspace: 'field', permission: 'workspace_auto', basis: 'workbench',
      managedLaunch: { sessionId: instance, confirmed: true } },
  });
  const old = pinned('old', 'Willow');
  const fresh = pinned('new', 'Reeds');
  const first = stabilizeSidebarGoals(null, directory('old', 'Willow'));
  assert.notEqual(stabilizeSidebarGoals(first, directory('new', 'Willow')), first);
  for (const [a, b] of [[old, fresh], [fresh, old]] as const) {
    const goals = directory(a.id, 'Renamed');
    for (const rows of [[a, b], [b, a]]) {
      const aligned = alignSidebarThreads(rows, goals);
      const groups = groupLoopsByGoal(aligned.map(thread => ({ hostId: null, thread })), goals);
      assert.equal(groups.length, 2);
      const live = groups.find(group => group.available)!;
      const waiting = groups.find(group => group.isolated)!;
      assert.equal(live.title, 'Renamed');
      assert.deepEqual(live.items.map(item => item.thread.id), [a.id]);
      assert.equal(waiting.title, b.loopx!.goalTitle);
      assert.equal(waiting.available, false);
      const isolated = waiting.items[0]!.thread;
      assert.equal(sidebarReceiver(isolated), undefined);
      assert.equal(buildWorkspaceChips([isolated], { needsYouGoals: new Set(['river']), label: () => 'field' })[0]?.waiting, false);
      assert.equal(buildWorkspaceChips([{ ...isolated, waiting: true }], { label: () => 'field' })[0]?.waiting, true);
    }
    assert.equal(sidebarReceiver(b)?.sessionId, b.id);
    assert.equal(alignSidebarThreads([b], directory(b.id, 'Restored'))[0], b);
    const preview = directory(undefined, 'Preview');
    assert.equal(alignSidebarThreads([b], preview)[0]?.loopxInfo?.instanceUnverified, true);
    const legacy = { ...b, loopx: { ...b.loopx!, goalInstanceId: null } };
    assert.equal(alignSidebarThreads([legacy], preview)[0], legacy);
    const missing = { ...a, loopx: { ...a.loopx!, goalMissing: true } };
    assert.equal(alignSidebarThreads([missing], goals)[0], missing);
  }
});
