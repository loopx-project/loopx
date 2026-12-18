import assert from 'node:assert/strict';
import { registerHooks } from 'node:module';
import { test } from 'node:test';
import * as React from 'react';
import type { ComponentProps } from 'react';
import { act, create, type ReactTestInstance, type ReactTestRenderer } from 'react-test-renderer';
import type { AgentInfo, Api, ChildForkReturnStatus, ForkResult, Thread } from '../src/api';
import { prefillComposerDraft } from '../src/components/Composer';
import { Menu, type MenuEntry } from '../src/components/Menu';
import { setLocale, t } from '../src/i18n';

registerHooks({
  load(url, context, next) {
    if (url.endsWith('.svg') || url.endsWith('.css')) {
      return { format: 'module', source: 'export default ""', shortCircuit: true };
    }
    return next(url, context);
  },
});

const { ForkResults, ForkReturnBar } = await import('../src/components/ForkResults');
const { HandoffComposer } = await import('../src/components/HandoffComposer');
const { useThreadActions } = await import('../src/components/ThreadActions');

(globalThis as unknown as { React: typeof React }).React = React;

const tick = () => new Promise<void>((resolve) => setImmediate(resolve));

const textOf = (node: ReactTestInstance): string =>
  node.children
    .map((child) => (typeof child === 'string' ? child : textOf(child)))
    .join('');

const hasClass = (node: ReactTestInstance, cls: string): boolean => {
  const raw = typeof node.props.className === 'string' ? node.props.className : '';
  return raw.split(/\s+/).includes(cls);
};

const renderers: ReactTestRenderer[] = [];
test.afterEach(async () => {
  setLocale('zh');
  for (const renderer of renderers.splice(0)) {
    await act(async () => renderer.unmount());
  }
});

function makeThread(overrides: Partial<Thread> & { id: string; title: string }): Thread {
  return {
    agent: 'codex',
    cwd: '/tmp/repo',
    cwdReal: '/tmp/repo',
    agentSessionId: 'sess-1',
    status: 'idle',
    pinned: false,
    permissionMode: 'auto_edit',
    model: null,
    effort: null,
    archivedAt: null,
    sectionId: null,
    forkedFrom: null,
    forkGroup: null,
    forkKind: null,
    forkTag: null,
    unread: false,
    preview: null,
    terminalActivity: false,
    waiting: false,
    queued: [],
    resumeCommand: null,
    createdAt: '2026-12-18T10:00:00Z',
    updatedAt: '2026-12-18T10:00:00Z',
    ...overrides,
  };
}

const CAPABLE_AGENT: AgentInfo = {
  id: 'codex',
  label: 'Codex',
  available: true,
  capabilities: {
    resume: true,
    approvals: true,
    permissionModes: ['ask', 'auto_edit', 'full_access'],
    effortLevels: [],
    images: false,
    deleteSession: false,
    history: true,
    quota: false,
    fork: true,
    forkAt: true,
    forkInto: false,
    modelCatalog: false,
  },
};

function makeForkResult(overrides: Partial<ForkResult> & { id: string; childId: string; childTitle: string }): ForkResult {
  return {
    rootId: 'root-1',
    sourceTurnId: 'turn-1',
    referenceId: 'ref-1',
    snapshotSeq: 12,
    text: '排查完成：定位到 snapshotSeq 边界并补齐回归测试。',
    returnedAt: '2026-12-18T10:05:00Z',
    adopted: false,
    ...overrides,
  };
}

test('ForkResults renders pending returns, hides adopted entries, supports expand/open/continue, readOnly & running guards, and error retry', async () => {
  setLocale('zh');
  const longText = [
    '第一行：子会话完成了日志审计与边界核查。',
    '第二行：确认 readOnly 令牌返回 403 且不修改状态。',
    '第三行：确认并发 continue 仅触发单次 turn.started。',
    '第四行：附带完整验证清单供主对话合入。',
  ].join('\n');

  let failNextRead = true;
  let failNextContinue = true;
  const continueCalls: Array<{ threadId: string; resultId: string }> = [];
  const openedChildren: string[] = [];
  let adoptedCallbacks = 0;

  let storedResults: ForkResult[] = [
    makeForkResult({
      id: 'res-pending-long',
      childId: 'child-a',
      childTitle: '审计分支 A',
      forkTag: '安全核查',
      text: longText,
      adopted: false,
    }),
    makeForkResult({
      id: 'res-pending-sibling',
      childId: 'child-b',
      childTitle: '备选分支 B',
      text: '<loopx-context kind="tools">\ninternal wire metadata\n</loopx-context>\n\n短结论：保留备选方案 B 不自动合入。',
      adopted: false,
    }),
    makeForkResult({
      id: 'res-already-adopted',
      childId: 'child-c',
      childTitle: '已采纳分支 C',
      text: '这条已采纳结果不应在待验收栏重复出现。',
      adopted: true,
    }),
  ];

  const api = {
    forkResults: async (_threadId: string) => {
      if (failNextRead) {
        failNextRead = false;
        throw new Error('网络抖动读取失败');
      }
      return storedResults.map((item) => ({ ...item }));
    },
    continueForkResult: async (threadId: string, resultId: string) => {
      continueCalls.push({ threadId, resultId });
      if (failNextContinue) {
        failNextContinue = false;
        throw new Error('主对话正忙，请稍后重试');
      }
      storedResults = storedResults.map((item) =>
        item.id === resultId ? { ...item, adopted: true } : item,
      );
      return { turnId: resultId, adopted: true, deduplicated: false };
    },
  } as unknown as Api;

  let renderer!: ReactTestRenderer;
  await act(async () => {
    renderer = create(
      <ForkResults
        api={api}
        threadId="root-1"
        revision={0}
        running={false}
        onOpen={(id) => openedChildren.push(id)}
        onAdopted={() => {
          adoptedCallbacks += 1;
        }}
      />,
    );
    await tick();
  });
  renderers.push(renderer);

  // 1. Initial read failure surfaces retryable alert, then loads pending items on retry.
  assert.match(textOf(renderer.root), /网络抖动读取失败/);
  const readRetryBtn = renderer.root.findAllByType('button').find((b) => textOf(b) === t('forkResults.retry'));
  assert.ok(readRetryBtn, 'read failure renders retry button');
  await act(async () => {
    readRetryBtn.props.onClick();
    await tick();
  });

  // Only the 2 pending results render; already-adopted child C is hidden.
  const cards = renderer.root.findAll((node) => node.type === 'article' && hasClass(node, 'fork-result'));
  assert.equal(cards.length, 2);
  assert.match(textOf(cards[0]), /审计分支 A/);
  assert.match(textOf(cards[0]), /安全核查/);
  assert.match(textOf(cards[0]), new RegExp(t('forkResults.pending')));
  assert.doesNotMatch(textOf(renderer.root), /loopx-context|internal wire metadata/);
  assert.match(textOf(cards[1]), /短结论：保留备选方案 B 不自动合入/);
  assert.doesNotMatch(textOf(renderer.root), /已采纳分支 C/);

  // 2. Long pending result starts collapsed with preview and expands on chevron click.
  assert.equal(cards[0].findAll((n) => n.type === 'p' && hasClass(n, 'fork-result-preview')).length, 1);
  assert.doesNotMatch(textOf(cards[0]), /第四行：附带完整验证清单/);
  const expandBtn = cards[0].find((n) => n.type === 'button' && hasClass(n, 'fork-result-expand'));
  await act(async () => {
    expandBtn.props.onClick();
    await tick();
  });
  const expandedCard = renderer.root.findAll((node) => node.type === 'article' && hasClass(node, 'fork-result'))[0];
  assert.ok(hasClass(expandedCard, 'open'));
  assert.match(textOf(expandedCard), /第四行：附带完整验证清单/);

  // 3. View original chat invokes onOpen(childId).
  const openBtn = expandedCard.findAllByType('button').find((b) => textOf(b).includes(t('forkResults.open')))!;
  await act(async () => {
    openBtn.props.onClick();
    await tick();
  });
  assert.deepEqual(openedChildren, ['child-a']);

  // 4. First continue attempt fails -> row alert renders retry; retrying adopts child-a and hides it while preserving sibling child-b.
  const continueBtn = expandedCard.findAllByType('button').find((b) => textOf(b).includes(t('forkResults.continue')))!;
  await act(async () => {
    continueBtn.props.onClick();
    await tick();
  });
  assert.equal(continueCalls.length, 1);
  assert.equal(adoptedCallbacks, 0);
  assert.match(textOf(renderer.root), /主对话正忙，请稍后重试/);

  const adoptRetryBtn = renderer.root
    .findAll((node) => node.type === 'article' && hasClass(node, 'fork-result'))[0]
    .findAllByType('button')
    .find((b) => textOf(b) === t('forkResults.retry'))!;
  await act(async () => {
    adoptRetryBtn.props.onClick();
    await tick();
  });
  assert.equal(continueCalls.length, 2);
  assert.equal(adoptedCallbacks, 1);

  const remainingCards = renderer.root.findAll((node) => node.type === 'article' && hasClass(node, 'fork-result'));
  assert.equal(remainingCards.length, 1, 'adopted card leaves pending mailbox while unaccepted sibling remains');
  assert.match(textOf(remainingCards[0]), /备选分支 B/);

  // 5. While main thread is running, continue button is disabled; in readOnly mode, continue button is hidden.
  await act(async () => {
    renderer.update(
      <ForkResults
        api={api}
        threadId="root-1"
        revision={1}
        running={true}
        onOpen={(id) => openedChildren.push(id)}
      />,
    );
    await tick();
  });
  const runningContinueBtn = renderer.root
    .findAllByType('button')
    .find((b) => textOf(b).includes(t('forkResults.continue')))!;
  assert.equal(runningContinueBtn.props.disabled, true);

  await act(async () => {
    renderer.update(
      <ForkResults
        api={api}
        threadId="root-1"
        revision={1}
        running={false}
        readOnly={true}
        onOpen={(id) => openedChildren.push(id)}
      />,
    );
    await tick();
  });
  assert.equal(
    renderer.root.findAllByType('button').some((b) => textOf(b).includes(t('forkResults.continue'))),
    false,
    'readOnly viewer cannot trigger adoption',
  );

  // 6. Once all results are adopted, ForkResults renders nothing (quiet zero-clutter state).
  storedResults = storedResults.map((item) => ({ ...item, adopted: true }));
  await act(async () => {
    renderer.update(
      <ForkResults
        api={api}
        threadId="root-1"
        revision={2}
        running={false}
        onOpen={(id) => openedChildren.push(id)}
      />,
    );
    await tick();
  });
  assert.equal(renderer.toJSON(), null);
});

test('ForkReturnBar reflects child eligibility, submits returnForkResult, switches between pending and adopted badges, and navigates back to main chat', async () => {
  setLocale('zh');
  let currentStatus: ChildForkReturnStatus = {
    eligible: false,
    reason: 'no_post_fork_turn',
    rootId: 'root-1',
    mainThreadId: 'root-1',
    sourceTurnId: null,
    latestReturn: null,
  };
  const returnedEvents: ForkResult[] = [];
  const openedMains: string[] = [];

  const api = {
    childForkReturnStatus: async (_threadId: string) => ({ ...currentStatus }),
    returnForkResult: async (threadId: string): Promise<ForkResult> => {
      const res = makeForkResult({
        id: 'ret-1',
        rootId: 'root-1',
        mainThreadId: 'main-seg-2',
        childId: threadId,
        childTitle: '子会话修复',
        adopted: false,
      });
      currentStatus = {
        eligible: true,
        rootId: 'root-1',
        mainThreadId: 'main-seg-2',
        sourceTurnId: res.sourceTurnId,
        latestReturn: res,
      };
      return res;
    },
  } as unknown as Api;

  let renderer!: ReactTestRenderer;
  await act(async () => {
    renderer = create(
      <ForkReturnBar
        api={api}
        threadId="child-1"
        updatedAt="2026-12-18T10:00:00Z"
        running={false}
        revision={0}
        onOpenMain={(id) => openedMains.push(id)}
        onReturned={(res) => returnedEvents.push(res)}
      />,
    );
    await tick();
  });
  renderers.push(renderer);

  // Ineligible child renders nothing.
  assert.equal(renderer.toJSON(), null);

  // Eligible child with finished post-fork turn shows ready prompt + return button.
  currentStatus = {
    eligible: true,
    rootId: 'root-1',
    mainThreadId: 'main-seg-2',
    sourceTurnId: 'turn-child-1',
    latestReturn: null,
  };
  await act(async () => {
    renderer.update(
      <ForkReturnBar
        api={api}
        threadId="child-1"
        updatedAt="2026-12-18T10:01:00Z"
        running={false}
        revision={1}
        onOpenMain={(id) => openedMains.push(id)}
        onReturned={(res) => returnedEvents.push(res)}
      />,
    );
    await tick();
  });
  assert.match(textOf(renderer.root), new RegExp(t('forkResults.ready')));
  const returnBtn = renderer.root.findAllByType('button').find((b) => textOf(b).includes(t('forkResults.return')))!;

  // Clicking "交回主对话" calls returnForkResult and switches to "已交回 · 待验收" + "回到主对话".
  await act(async () => {
    returnBtn.props.onClick();
    await tick();
  });
  assert.equal(returnedEvents.length, 1);
  assert.match(textOf(renderer.root), new RegExp(t('forkResults.returnedPending')));

  const openMainBtn = renderer.root.findAllByType('button').find((b) => textOf(b).includes(t('forkResults.openMain')))!;
  await act(async () => {
    openMainBtn.props.onClick();
    await tick();
  });
  assert.deepEqual(openedMains, ['main-seg-2']);

  // When main adopts the result, revision refresh renders "已交回 · 已采纳".
  currentStatus = {
    ...currentStatus,
    latestReturn: { ...currentStatus.latestReturn!, adopted: true },
  };
  await act(async () => {
    renderer.update(
      <ForkReturnBar
        api={api}
        threadId="child-1"
        updatedAt="2026-12-18T10:02:00Z"
        running={false}
        revision={2}
        readOnly={true}
        onOpenMain={(id) => openedMains.push(id)}
        onReturned={(res) => returnedEvents.push(res)}
      />,
    );
    await tick();
  });
  assert.match(textOf(renderer.root), new RegExp(t('forkResults.returnedAdopted')));
});

test('ThreadActions exposes return-fork-result on forked child menus and HandoffComposer background toggle keeps focus in parent thread on submit', async () => {
  setLocale('zh');
  const keys = ['window', 'document', 'requestAnimationFrame', 'cancelAnimationFrame'] as const;
  const previous = keys.map((key) => Object.getOwnPropertyDescriptor(globalThis, key));
  Object.assign(globalThis, {
    window: Object.assign(new EventTarget(), { setTimeout, clearTimeout }),
    document: Object.assign(new EventTarget(), { querySelector: () => null }),
    requestAnimationFrame: () => 0,
    cancelAnimationFrame() {},
  });

  try {
    const parentThread = makeThread({ id: 'root-1', title: '主对话' });
    const childThread = makeThread({
      id: 'child-1',
      title: '后台分支',
      forkedFrom: 'root-1',
      forkGroup: 'root-1',
      forkKind: 'handoff',
    });
    const runningChild = makeThread({
      ...childThread,
      id: 'child-running',
      status: 'running',
    });

    const returnedChildIds: string[] = [];
    const forkCalls: Array<{ threadId: string; opts: Record<string, unknown> }> = [];
    const openedThreads: Thread[] = [];
    const changedThreads: Thread[] = [];

    const api = {
      demo: false,
      referenceMachine: async () => ({ machineId: 'mach-1' }),
      forkOptions: async () => ({ worktree: { available: false, branch: null, changes: 0 } }),
      models: async () => [],
      returnForkResult: async (threadId: string): Promise<ForkResult> => {
        returnedChildIds.push(threadId);
        return makeForkResult({
          id: 'ret-menu-1',
          rootId: 'root-1',
          mainThreadId: 'root-1',
          childId: threadId,
          childTitle: '后台分支',
        });
      },
      thread: async (id: string) => (id === 'root-1' ? parentThread : childThread),
      forkThread: async (threadId: string, opts: Record<string, unknown>) => {
        forkCalls.push({ threadId, opts });
        return makeThread({
          id: `forked-${forkCalls.length}`,
          title: '新建后台子会话',
          forkedFrom: threadId,
          forkGroup: 'root-1',
          forkKind: (opts.forkKind as 'fork' | 'handoff') ?? 'handoff',
        });
      },
    } as unknown as Api;

    let actionsApi!: ReturnType<typeof useThreadActions>;
    let latestLayer: React.ReactNode = null;

    function Harness() {
      actionsApi = useThreadActions({
        api,
        agents: [CAPABLE_AGENT],
        sections: [],
        todos: [],
        onTodosChange: () => {},
        onThreadChange: (th) => changedThreads.push(th),
        onThreadRemove: () => {},
        onThreadOpen: (th) => openedThreads.push(th),
        onMarkedUnread: () => {},
        onSectionsChange: () => {},
        onOpenTerminal: () => {},
        onOpenFiles: () => {},
        onError: (err) => assert.fail(String(err)),
        onBusy: () => {},
        onArchived: () => {},
        markdownOf: async () => '',
      });
      latestLayer = actionsApi.layer;
      return null;
    }

    let renderer!: ReactTestRenderer;
    await act(async () => {
      renderer = create(<Harness />);
      await tick();
    });
    renderers.push(renderer);

    const currentMenuEntries = (): Exclude<MenuEntry, 'separator'>[] => {
      const fragment = latestLayer as React.ReactElement<{ children: React.ReactNode[] }>;
      const menuEl = fragment.props.children.find(
        (child): child is React.ReactElement<{ items: MenuEntry[] }> =>
          React.isValidElement(child) && child.type === Menu,
      );
      assert.ok(menuEl, 'expected Menu in ThreadActions layer');
      return menuEl.props.items.filter((entry): entry is Exclude<MenuEntry, 'separator'> => entry !== 'separator');
    };

    // 1. Root thread does NOT show return-fork-result; forked child shows it in both list and page menus.
    await act(async () => {
      actionsApi.openThreadMenu(parentThread, 8, 8);
    });
    assert.equal(currentMenuEntries().some((item) => item.id === 'return-fork-result'), false);

    await act(async () => {
      actionsApi.openThreadMenu(runningChild, 8, 8);
    });
    const runningReturnItem = currentMenuEntries().find((item) => item.id === 'return-fork-result');
    assert.ok(runningReturnItem && !('submenu' in runningReturnItem));
    assert.equal(runningReturnItem.disabled, true, 'running child disables return-fork-result until turn completes');

    await act(async () => {
      actionsApi.openPageMenu(childThread, 8, 8);
    });
    const childReturnItem = currentMenuEntries().find((item) => item.id === 'return-fork-result');
    assert.ok(childReturnItem && !('submenu' in childReturnItem) && childReturnItem.onSelect);
    assert.equal(childReturnItem.label, t('forkResults.return'));
    assert.equal(childReturnItem.disabled, false);

    await act(async () => {
      childReturnItem.onSelect!();
      await tick();
    });
    assert.deepEqual(returnedChildIds, ['child-1']);
    assert.deepEqual(openedThreads.map((th) => th.id), ['root-1']);

    // 2. HandoffComposer background toggle submits background=true and keeps focus on parent (onThreadChange vs onThreadOpen).
    const draftKey = 'handoff-bg-test-draft';
    prefillComposerDraft(draftKey, '在后台完成边界测试并交回结果');

    const confirmedChoices: Array<Parameters<ComponentProps<typeof HandoffComposer>['onConfirm']>[0]> = [];
    let composerRenderer!: ReactTestRenderer;
    await act(async () => {
      composerRenderer = create(
        <HandoffComposer
          api={api}
          agents={[CAPABLE_AGENT]}
          draftKey={draftKey}
          target={{
            thread: parentThread,
            mode: 'handoff',
            worktreeAvailable: false,
            worktreeBranch: null,
            worktreeChanges: 0,
          }}
          onError={(msg) => assert.fail(msg)}
          onConfirm={async (choice) => {
            confirmedChoices.push(choice);
            await actionsApi.submitHandoff(parentThread, choice);
          }}
          onCancel={() => {}}
        />,
        {
          createNodeMock: () => ({
            style: {},
            querySelector: () => null,
            contains: () => false,
            getBoundingClientRect: () => ({ height: 0, width: 0, top: 0, left: 0, right: 0, bottom: 0 }),
            focus() {},
            setSelectionRange() {},
          }),
        },
      );
      await tick();
    });
    renderers.push(composerRenderer);

    const bgToggle = composerRenderer.root.find(
      (node) => node.type === 'button' && hasClass(node, 'handoff-bg-toggle'),
    );
    assert.equal(bgToggle.props['aria-pressed'], false);

    await act(async () => {
      bgToggle.props.onClick();
      await tick();
    });
    const bgToggleAfter = composerRenderer.root.find(
      (node) => node.type === 'button' && hasClass(node, 'handoff-bg-toggle'),
    );
    assert.equal(bgToggleAfter.props['aria-pressed'], true);

    const sendBtn = composerRenderer.root.find(
      (node) => node.type === 'button' && node.props['aria-label'] === t('actions.handoffInBackground'),
    );
    await act(async () => {
      sendBtn.props.onClick();
      await tick();
    });

    assert.equal(confirmedChoices.length, 1);
    assert.equal(confirmedChoices[0].background, true);
    assert.equal(confirmedChoices[0].firstMessage, '在后台完成边界测试并交回结果');
    assert.equal(forkCalls.length, 1);
    assert.deepEqual(changedThreads.map((th) => th.id), ['forked-1'], 'background fork updates sidebar list without switching active thread');
    assert.deepEqual(openedThreads.map((th) => th.id), ['root-1'], 'background fork must not navigate away from parent thread');
  } finally {
    for (const renderer of renderers.splice(0)) {
      await act(async () => renderer.unmount());
    }
    keys.forEach((key, i) => {
      const descriptor = previous[i];
      if (descriptor) Object.defineProperty(globalThis, key, descriptor);
      else Reflect.deleteProperty(globalThis, key);
    });
  }
});
