import assert from 'node:assert/strict';
import test from 'node:test';
import * as React from 'react';
import { act, create, type ReactTestInstance } from 'react-test-renderer';
import { ApiError, type Api, type GitBranchDiff, type GitDiff, type GitStatus, type GitTarget, type GitWorktree } from '../src/api';
import { GitPanel } from '../src/components/GitPanel';
import { TurnGitChangesCard } from '../src/components/TurnGitChangesCard';
import { applyManagerEvent, parseManagerHistory, parseManagerTurnChanges, type ManagerTurn } from '../src/loopx/manager';

const textOf = (node: ReactTestInstance | string): string =>
  typeof node === 'string' ? node : node.children.map(textOf).join('');

const HASH_A = 'a'.repeat(40);
const HASH_B = 'b'.repeat(40);
const HASH_C = 'c'.repeat(40);
const HASH_D = 'd'.repeat(40);

function installWindowStub(t: test.TestContext) {
  const prevWindow = (globalThis as { window?: unknown }).window;
  (globalThis as { window?: unknown }).window = {
    addEventListener: () => {},
    removeEventListener: () => {},
    history: { state: {}, pushState: () => {}, back: () => {} },
  };
  t.after(() => {
    if (prevWindow === undefined) delete (globalThis as { window?: unknown }).window;
    else (globalThis as { window?: unknown }).window = prevWindow;
  });
}

test('parseManagerTurnChanges and manager history/events parse valid snapshots and drop invalid hashes', () => {
  const raw = {
    worktree_rel: '.worktrees/slice-a',
    branch: 'codex/slice-a',
    before_ref: HASH_A,
    after_ref: HASH_B,
    files: [{ path: 'src/app.ts', status: 'M', added: 12, removed: 3 }],
    added: 12,
    removed: 3,
    total_files: 1,
    truncated: false,
    other_worktrees: [{
      worktree_rel: '.worktrees/slice-b',
      branch: 'codex/slice-b',
      before_ref: HASH_C,
      after_ref: HASH_D,
      files: [{ path: 'README.md', status: 'A', added: 5, removed: 0 }],
      added: 5,
      removed: 0,
      total_files: 1,
      truncated: false,
    }],
  };

  const parsed = parseManagerTurnChanges(raw);
  assert.ok(parsed);
  assert.equal(parsed.branch, 'codex/slice-a');
  assert.equal(parsed.files[0]?.path, 'src/app.ts');
  assert.equal(parsed.otherWorktrees?.length, 1);

  assert.equal(parseManagerTurnChanges({ ...raw, before_ref: 'not-a-hash' }), undefined);
  assert.equal(parseManagerTurnChanges({ ...raw, schema_version: 'unknown_v999' }), undefined);
  const unknownStatus = parseManagerTurnChanges({
    ...raw,
    schema_version: 'git_turn_changes_v0',
    files: [{ path: 'src/app.ts', status: 'Z', added: 1, removed: 0 }],
  });
  assert.equal(unknownStatus?.files[0]?.status, '?');

  const history = parseManagerHistory([
    { message_id: 'm1', role: 'agent', text: 'Done.', turn_id: 't1', git_changes: raw },
  ]);
  assert.equal(history.length, 1);
  assert.equal(history[0]?.gitChanges?.totalFiles, 1);

  const live: ManagerTurn = { turnId: 't1', eventsPath: '/events', state: 'streaming', steps: [], answer: '', error: null };
  const afterEvent = applyManagerEvent(live, { id: 'e1', kind: 'git.changes', payload: raw });
  assert.equal(afterEvent.gitChanges?.afterRef, HASH_B);
});

test('GitPanel hides single-worktree switcher, switches across multiple worktrees, and loads Branch diff on Goal target', async t => {
  installWindowStub(t);
  const calls: Array<{ fn: string; target: unknown; args: unknown[] }> = [];
  const worktrees: GitWorktree[] = [
    { path: '/repo', relPath: '', name: 'repo', branch: 'main', head: HASH_A, main: true, dirtyCount: 0, baseBranch: 'main', aheadOfBase: 0 },
    { path: '/repo/.worktrees/s1', relPath: '.worktrees/s1', name: 's1', branch: 'codex/s1', head: HASH_B, main: false, dirtyCount: 1, baseBranch: 'main', aheadOfBase: 2 },
  ];
  const makeApi = (wtList: GitWorktree[]): Api => ({
    gitWorktrees: async (target: string | GitTarget) => {
      calls.push({ fn: 'worktrees', target, args: [] });
      return { worktrees: wtList };
    },
    gitStatus: async (target: string | GitTarget, _signal?: AbortSignal, worktree?: string | null): Promise<GitStatus> => {
      calls.push({ fn: 'status', target, args: [worktree] });
      return {
        isRepo: true,
        root: worktree ? `/repo/${worktree}` : '/repo',
        branch: worktree ? 'codex/s1' : 'main',
        upstream: null,
        ahead: null,
        behind: null,
        head: worktree ? HASH_B : HASH_A,
        operation: false,
        files: worktree ? [{ path: 'draft.ts', index: '?', worktree: '?' }] : [],
        agentBusy: false,
        fetchedAt: null,
      };
    },
    gitBranchDiff: async (target: string | GitTarget, opts?: { worktree?: string | null }): Promise<GitBranchDiff> => {
      calls.push({ fn: 'branchDiff', target, args: [opts] });
      return {
        baseRef: 'main',
        mergeBase: HASH_A,
        head: HASH_B,
        files: [{ path: 'src/feature.ts', status: 'M', added: 9, removed: 2 }],
        added: 9,
        removed: 2,
        truncated: false,
      };
    },
    gitDiff: async (target: string | GitTarget, path: string, staged: boolean, commit?: string, _signal?: AbortSignal, opts?: Record<string, unknown>): Promise<GitDiff> => {
      calls.push({ fn: 'diff', target, args: [path, staged, commit, opts] });
      return { text: '@@ -1 +1 @@\n-old\n+new\n', binary: false, truncated: false, untracked: false };
    },
  } as unknown as Api);

  // 1) Single worktree -> no switcher rendered
  let single!: ReturnType<typeof create>;
  await act(async () => {
    single = create(React.createElement(GitPanel, {
      api: makeApi([worktrees[0]!]),
      target: { kind: 'goal', goalId: 'goal-1' },
      phone: false,
      running: false,
      onClose: () => {},
    }));
  });
  assert.equal(single.root.findAll(n => n.props['data-git-worktrees'] === 'true').length, 0);
  await act(async () => { single.unmount(); });

  // 2) Multiple worktrees -> switcher rendered, switching + Branch tab + opening file diff
  let multi!: ReturnType<typeof create>;
  await act(async () => {
    multi = create(React.createElement(GitPanel, {
      api: makeApi(worktrees),
      target: { kind: 'goal', goalId: 'goal-1' },
      phone: false,
      running: false,
      onClose: () => {},
    }));
  });
  const switcher = multi.root.find(n => n.props['data-git-worktrees'] === 'true');
  const wtButtons = switcher.findAllByType('button');
  assert.equal(wtButtons.length, 2);

  await act(async () => { wtButtons[1]!.props.onClick(); });
  const tabs = multi.root.findAll(n => n.type === 'button' && n.props.role === 'tab');
  const branchTab = tabs.find(b => /Branch|分支|ブランチ/.test(textOf(b)));
  assert.ok(branchTab);
  await act(async () => { branchTab!.props.onClick(); });

  const branchPanel = multi.root.find(n => n.props['data-git-branch-panel'] === 'true');
  assert.match(textOf(branchPanel), /feature\.ts/);
  assert.match(textOf(branchPanel), /\+9/);
  const fileBtn = branchPanel.findAllByType('button').find(b => textOf(b).includes('feature.ts'));
  assert.ok(fileBtn);
  await act(async () => { fileBtn!.props.onClick(); });

  assert.match(textOf(multi.root), /\+new/);
  const diffCall = calls.find(c => c.fn === 'diff');
  assert.deepEqual(diffCall?.target, { kind: 'goal', goalId: 'goal-1' });
  assert.deepEqual(diffCall?.args[3], { worktree: '.worktrees/s1', base: HASH_A });
  await act(async () => { multi.unmount(); });
});

test('TurnGitChangesCard lazily loads hash-range diff and handles snapshot_unavailable gracefully', async () => {
  const opened: unknown[] = [];
  let mode: 'ok' | 'gc' = 'ok';
  const diffCalls: unknown[] = [];
  const api = {
    gitDiff: async (target: unknown, path: string, staged: boolean, commit?: string, _sig?: AbortSignal, opts?: unknown): Promise<GitDiff> => {
      diffCalls.push({ target, path, staged, commit, opts });
      if (mode === 'gc') throw new ApiError('Snapshot gone', { gitCode: 'snapshot_unavailable' }, 404);
      return { text: '@@ -1 +1 @@\n-before\n+after\n', binary: false, truncated: false, untracked: false };
    },
  } as unknown as Api;

  const changes = {
    worktreeRel: '.worktrees/slice-a',
    branch: 'codex/slice-a',
    beforeRef: HASH_A,
    afterRef: HASH_B,
    files: [{ path: 'src/demo.ts', status: 'M' as const, added: 4, removed: 1 }],
    added: 4,
    removed: 1,
    totalFiles: 1,
    truncated: false,
  };

  let tree!: ReturnType<typeof create>;
  await act(async () => {
    tree = create(React.createElement(TurnGitChangesCard, {
      api,
      goalId: 'goal-demo',
      changes,
      onOpenGit: opts => opened.push(opts),
    }));
  });
  assert.equal(diffCalls.length, 0, 'collapsed card must not fetch diffs eagerly');
  assert.match(textOf(tree.root), /\+4/);
  assert.match(textOf(tree.root), /codex\/slice-a/);

  // Open in Git icon button triggers callback directly
  const openBtn = tree.root.findAllByType('button').find(b => b.props.className?.includes('turn-git-open'));
  assert.ok(openBtn);
  await act(async () => { openBtn!.props.onClick(); });
  assert.deepEqual(opened, [{ worktree: '.worktrees/slice-a', tab: 'branch' }]);

  // Expand card, then expand file -> lazy range diff fetch
  const headBtn = tree.root.findAllByType('button').find(b => b.props.className?.includes('changes-head'));
  assert.ok(headBtn);
  await act(async () => { headBtn!.props.onClick(); });
  const rowBtn = tree.root.findAllByType('button').find(b => b.props.className?.includes('changes-row'));
  assert.ok(rowBtn);
  await act(async () => { rowBtn!.props.onClick(); });

  assert.equal(diffCalls.length, 1);
  assert.deepEqual(diffCalls[0], {
    target: { kind: 'goal', goalId: 'goal-demo' },
    path: 'src/demo.ts',
    staged: false,
    commit: undefined,
    opts: { worktree: '.worktrees/slice-a', from: HASH_A, to: HASH_B },
  });
  assert.match(textOf(tree.root), /\+after/);
  await act(async () => { tree.unmount(); });

  // GC / snapshot_unavailable path renders honest localized alert
  mode = 'gc';
  await act(async () => {
    tree = create(React.createElement(TurnGitChangesCard, {
      api,
      goalId: 'goal-demo',
      changes,
    }));
  });
  await act(async () => {
    tree.root.findAllByType('button').find(b => b.props.className?.includes('changes-head'))!.props.onClick();
  });
  await act(async () => {
    tree.root.findAllByType('button').find(b => b.props.className?.includes('changes-row'))!.props.onClick();
  });
  const alertNode = tree.root.find(n => n.props.role === 'alert');
  assert.ok(textOf(alertNode).length > 0);
  await act(async () => { tree.unmount(); });
});

test('GitPanel normalizes outside-checkout basename initialWorktree to relPath so pill renders selected', async t => {
  installWindowStub(t);
  const worktrees: GitWorktree[] = [
    { path: '/repo', relPath: '', name: 'repo', branch: 'main', head: HASH_A, main: true, dirtyCount: 0, baseBranch: 'main', aheadOfBase: 0 },
    { path: '/outside/sibling-wt', relPath: '/outside/sibling-wt', name: 'sibling-wt', branch: 'codex/sibling', head: HASH_B, main: false, dirtyCount: 1, baseBranch: 'main', aheadOfBase: 1 },
  ];
  const api = {
    gitWorktrees: async () => ({ worktrees }),
    gitStatus: async (_target: string | GitTarget, _signal?: AbortSignal, worktree?: string | null): Promise<GitStatus> => ({
      isRepo: true,
      root: worktree === 'sibling-wt' || worktree === '/outside/sibling-wt' ? '/outside/sibling-wt' : '/repo',
      branch: worktree === 'sibling-wt' || worktree === '/outside/sibling-wt' ? 'codex/sibling' : 'main',
      upstream: null,
      ahead: null,
      behind: null,
      head: worktree === 'sibling-wt' || worktree === '/outside/sibling-wt' ? HASH_B : HASH_A,
      operation: false,
      files: [],
      agentBusy: false,
      fetchedAt: null,
    }),
    gitBranchDiff: async (): Promise<GitBranchDiff> => ({
      baseRef: 'main',
      mergeBase: HASH_A,
      head: HASH_B,
      files: [],
      added: 0,
      removed: 0,
      truncated: false,
    }),
  } as unknown as Api;

  let panel!: ReturnType<typeof create>;
  await act(async () => {
    panel = create(React.createElement(GitPanel, {
      api,
      target: { kind: 'goal', goalId: 'goal-outside' },
      initialWorktree: 'sibling-wt',
      initialTab: 'branch',
      phone: false,
      running: false,
      onClose: () => {},
    }));
  });
  const switcher = panel.root.find(n => n.props['data-git-worktrees'] === 'true');
  const wtButtons = switcher.findAllByType('button');
  assert.equal(wtButtons.length, 2);
  assert.equal(wtButtons[0]!.props['aria-selected'], false);
  assert.equal(wtButtons[1]!.props['aria-selected'], true);
  assert.match(wtButtons[1]!.props.className, /is-active/);
  await act(async () => { panel.unmount(); });
});

test('GitPanel normalizes full-path internal linked worktree initialWorktree to relPath so pill renders selected', async t => {
  installWindowStub(t);
  const worktrees: GitWorktree[] = [
    { path: '/repo', relPath: '', name: 'repo', branch: 'main', head: HASH_A, main: true, dirtyCount: 0, baseBranch: 'main', aheadOfBase: 0 },
    { path: '/repo/.worktrees/s1', relPath: '.worktrees/s1', name: 's1', branch: 'codex/s1', head: HASH_B, main: false, dirtyCount: 1, baseBranch: 'main', aheadOfBase: 1 },
  ];
  const api = {
    gitWorktrees: async () => ({ worktrees }),
    gitStatus: async (_target: string | GitTarget, _signal?: AbortSignal, worktree?: string | null): Promise<GitStatus> => ({
      isRepo: true,
      root: worktree ? '/repo/.worktrees/s1' : '/repo',
      branch: worktree ? 'codex/s1' : 'main',
      upstream: null,
      ahead: null,
      behind: null,
      head: worktree ? HASH_B : HASH_A,
      operation: false,
      files: [],
      agentBusy: false,
      fetchedAt: null,
    }),
    gitBranchDiff: async (): Promise<GitBranchDiff> => ({
      baseRef: 'main',
      mergeBase: HASH_A,
      head: HASH_B,
      files: [],
      added: 0,
      removed: 0,
      truncated: false,
    }),
  } as unknown as Api;

  let panel!: ReturnType<typeof create>;
  await act(async () => {
    panel = create(React.createElement(GitPanel, {
      api,
      target: { kind: 'goal', goalId: 'goal-internal-fullpath' },
      initialWorktree: '/repo/.worktrees/s1',
      initialTab: 'branch',
      phone: false,
      running: false,
      onClose: () => {},
    }));
  });
  const switcher = panel.root.find(n => n.props['data-git-worktrees'] === 'true');
  const wtButtons = switcher.findAllByType('button');
  assert.equal(wtButtons.length, 2);
  assert.equal(wtButtons[0]!.props['aria-selected'], false);
  assert.equal(wtButtons[1]!.props['aria-selected'], true);
  assert.match(wtButtons[1]!.props.className, /is-active/);
  await act(async () => { panel.unmount(); });
});

test('GitPanel keeps the confirmed checkout for default, explicit primary and failed switches', async t => {
  installWindowStub(t);
  const main = { path: '/repo', relPath: '', name: 'repo', branch: 'main', head: HASH_A, main: true, dirtyCount: 0, baseBranch: 'main', aheadOfBase: 0 } satisfies GitWorktree;
  const linked = { ...main, path: '/repo/.worktrees/s1', relPath: '.worktrees/s1', name: 's1', branch: 'feature', head: HASH_B, main: false };
  const status = (worktree?: string | null): GitStatus => {
    const wt = worktree === '.' || worktree === main.path || worktree === main.name ? main : linked;
    return {
      isRepo: true, root: wt.path, branch: wt.branch, head: wt.head, upstream: 'origin/' + wt.branch,
      ahead: 0, behind: 1, files: [], operation: false, agentBusy: false, fetchedAt: null,
    };
  };
  let rejectStatus: ((error: Error) => void) | undefined;
  let holdStatus = false;
  const reads: Array<string | null | undefined> = [];
  const operations: Array<string | null | undefined> = [];
  const api = {
    gitWorktrees: async () => ({ worktrees: [main, linked] }),
    gitStatus: async (_target: GitTarget, _signal?: AbortSignal, worktree?: string | null) => {
      reads.push(worktree);
      if (holdStatus) await new Promise<void>((_resolve, reject) => { rejectStatus = reject; });
      return status(worktree);
    },
    gitOperate: async (_target: GitTarget, operation: 'fetch' | 'pull', worktree?: string | null) => {
      operations.push(worktree);
      return { operation, changed: true, status: status(worktree), statusError: false };
    },
  } as unknown as Api;
  let panel!: ReturnType<typeof create>;
  const mount = async (initialWorktree?: string | null) => {
    await act(async () => {
      panel = create(React.createElement(GitPanel, {
        api, threadId: 'linked-thread', initialWorktree, phone: false, running: false, onClose() {},
      }));
    });
  };
  const buttons = () => panel.root.findByProps({ 'data-git-worktrees': 'true' }).findAllByType('button');
  const clickMain = async () => { await act(async () => { buttons()[0]!.props.onClick(); }); };
  const pull = () => panel.root.findByProps({ className: 'git-actions' }).findByProps({ className: 'primary-btn' });
  const assertCheckout = (wt: GitWorktree) => {
    assert.equal(buttons().find(button => button.props['aria-selected'])?.props.title, wt.relPath || wt.path);
    assert.equal(textOf(panel.root.findByProps({ className: 'git-branch' })), wt.branch);
  };

  await mount();
  assertCheckout(linked);
  assert.equal(reads.at(-1), null);

  holdStatus = true;
  await clickMain();
  assertCheckout(linked);
  assert.equal(pull().props.disabled, true);
  assert.ok(rejectStatus);
  await act(async () => { rejectStatus!(new Error('read failed')); });
  holdStatus = false;
  assertCheckout(linked);
  assert.equal(pull().props.disabled, false);
  await act(async () => { pull().props.onClick(); });
  assert.deepEqual(operations, [null]);

  await clickMain();
  assertCheckout(main);
  assert.equal(reads.at(-1), '.');
  await act(async () => { pull().props.onClick(); });
  assert.deepEqual(operations, [null, '.']);
  await act(async () => { buttons()[1]!.props.onClick(); });
  assertCheckout(linked);
  await act(async () => { panel.unmount(); });

  // Explicit primary aliases must not fall back to the thread's linked cwd on a later action.
  for (const initial of ['.', main.path, main.name]) {
    await mount(initial);
    assertCheckout(main);
    await act(async () => { pull().props.onClick(); });
    assert.equal(operations.at(-1), '.');
    await act(async () => { panel.unmount(); });
  }
});
