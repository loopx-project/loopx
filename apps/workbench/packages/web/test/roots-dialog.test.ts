import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { act, create, type ReactTestInstance, type ReactTestRenderer } from 'react-test-renderer';
import { RootsDialog } from '../src/components/Projects.js';
import { DirectoryPicker } from '../src/components/DirectoryPicker.js';
import { Api, type ProjectDirectoryInfo } from '../src/api.js';

const api = new Api('test-token');
const roots = [{ path: '/home/test/code', removable: true }];
const tick = () => new Promise<void>((resolve) => setImmediate(resolve));

/** The daemon's answer for the home directory: itself unselectable, its folders listed. */
const homeAnswer = (overrides: Partial<ProjectDirectoryInfo> = {}): ProjectDirectoryInfo => ({
  path: '/home/test', parent: null, allowed: false, selectable: false,
  directories: [{ name: 'code', path: '/home/test/code' }], ...overrides,
});

/** A picker api that answers only the reads it was given; everything else fails loudly. */
const pickerApi = (answers: Record<string, ProjectDirectoryInfo | Error>, reads: string[] = [], adds: string[] = []) => ({
  projectDirectories: (path?: string) => {
    reads.push(path ?? '');
    const answer = answers[path ?? ''];
    if (!answer) return Promise.reject(new Error(`unexpected read: ${path ?? '(home)'}`));
    if (answer instanceof Error) return Promise.reject(answer);
    return Promise.resolve(answer);
  },
  addWorkdir: (path: string) => {
    adds.push(path);
    return Promise.resolve({ workdirs: [path], roots: [{ path, removable: true }] });
  },
  workdirs: () => Promise.reject(new Error('unexpected workdirs read')),
} as unknown as Api);

const mountPicker = async (props: Partial<Parameters<typeof DirectoryPicker>[0]> = {}) => {
  let view: ReactTestRenderer;
  await act(async () => {
    view = create(createElement(DirectoryPicker, {
      api, roots: [], selected: '', machine: '',
      onRootsChange: () => {}, onManageRoots: () => {}, onSelect: () => {}, onClose: () => {},
      ...props,
    }));
    await tick();
  });
  return view!;
};

const folderRows = (view: ReactTestRenderer): ReactTestInstance[] =>
  view.root.findAll((node) => node.props.className === 'project-browser-folder');

const confirmButton = (view: ReactTestRenderer): ReactTestInstance =>
  view.root.find((node) => node.props.className === 'primary');

const buttonWith = (view: ReactTestRenderer, label: string): ReactTestInstance =>
  view.root.find((node) => node.type === 'button' && node.props.children === label);

/** Dialog listens for Escape on the document; the renderer has none, so a bare one stands in. */
const withDocument = async (run: () => Promise<void>) => {
  const previous = globalThis.document;
  Object.assign(globalThis, { document: new EventTarget() });
  try { await run(); }
  finally {
    if (previous) globalThis.document = previous;
    else Reflect.deleteProperty(globalThis, 'document');
  }
};

test('the roots form offers the tree instead of a typed path alone', () => {
  const html = renderToStaticMarkup(createElement(RootsDialog, {
    api, roots, onChange: () => {}, onCancel: () => {},
  }));
  assert.ok(html.includes('浏览…'), 'the browse affordance stands on the add row');
  assert.ok(html.includes('/home/test/code'), 'the configured roots are still listed');
});

test('the directory tree keeps a one-tap way home', () => {
  const html = renderToStaticMarkup(createElement(DirectoryPicker, {
    api, roots: ['/home/test/code'], selected: '', machine: '',
    onRootsChange: () => {}, onManageRoots: () => {}, onSelect: () => {}, onClose: () => {},
  }));
  assert.ok(html.includes('家目录'), 'the home shortcut is in the foot links');
});

test('an empty tree opens on the first home answer alone: its folders show, itself unoffered', async () => {
  const reads: string[] = [];
  const adds: string[] = [];
  // Only the pathless read answers; a read of the home path itself must never be needed.
  await withDocument(async () => {
    const view = await mountPicker({ api: pickerApi({ '': homeAnswer() }, reads, adds) });
    try {
    assert.deepEqual(reads, [''], 'the opening read is the one pathless call');
    const rows = folderRows(view);
    assert.deepEqual(rows.map((row) => row.props.title), ['/home/test', '/home/test/code'],
      'the home row and its folders stand from the first answer, no second read');
    assert.ok(confirmButton(view).props.disabled, 'nothing is picked, so nothing can be confirmed');

    // The home row is marked unselectable by the same answer: picking it cannot enable the add.
    await act(async () => { rows[0].props.onClick(); await tick(); });
    assert.ok(confirmButton(view).props.disabled, 'the home directory itself stays unconfirmable');
    await act(async () => { confirmButton(view).props.onClick(); await tick(); });
    assert.deepEqual(adds, [], 'a failed second read never leads to an add of the home directory');
    assert.deepEqual(reads, [''], 'no follow-up read of the home path was issued at all');
    } finally {
      act(() => view.unmount());
    }
  });
});

test('a late home answer cannot undo a newer direct pick', async () => {
  let releaseHome: (info: ProjectDirectoryInfo) => void = () => {};
  const heldHome = new Promise<ProjectDirectoryInfo>((resolve) => { releaseHome = resolve; });
  const project = '/home/test/code';
  const api = {
    projectDirectories: (path?: string) => {
      if (path === project) return Promise.resolve(homeAnswer({ path: project, parent: '/home/test', allowed: true, selectable: true, directories: [] }));
      if (path === '~' || path === '/home/test') return heldHome;
      return Promise.reject(new Error(`unexpected read: ${path ?? '(home)'}`));
    },
    addWorkdir: () => Promise.reject(new Error('nothing outside the roots was picked')),
  } as unknown as Api;
  await withDocument(async () => {
    const view = await mountPicker({ api, roots: [project] });
    try {
    // The jump home is answered late; the person has picked the project root in the meantime.
    await act(async () => { buttonWith(view, '家目录').props.onClick(); await tick(); });
    await act(async () => { folderRows(view).find((row) => row.props.title === project)!.props.onClick(); await tick(); });
    await act(async () => { releaseHome(homeAnswer()); await tick(); });

    const picked = folderRows(view).find((row) => row.props.title === project)!;
    assert.equal(picked.props['aria-pressed'], true, 'the direct pick survives the late jump');
    assert.equal(folderRows(view).find((row) => row.props.title === '/home/test')?.props['aria-pressed'] ?? false, false,
      'the late home answer does not select the home row');
    assert.ok(!confirmButton(view).props.disabled, 'the picked project stays confirmable');
    } finally {
      act(() => view.unmount());
    }
  });
});
