import assert from 'node:assert/strict';
import { test } from 'node:test';
import { createElement } from 'react';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';
import { ComposerMenu } from '../src/components/ComposerMenu.js';
import { composerSendRoute } from '../src/components/Composer.js';

const baseProps = {
  commands: [],
  running: false,
  attachTitle: 'Upload',
  onAttach: () => undefined,
  onBrowse: () => undefined,
  onGoal: () => undefined,
};

test('the plus menu turns on explicit task dispatch and closes the menu', async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  const calls: string[] = [];
  let renderer!: ReactTestRenderer;
  await act(async () => {
    renderer = create(createElement(ComposerMenu, {
      ...baseProps,
      close: () => calls.push('close'),
      dispatchMode: { active: false, disabled: false, onChange: active => calls.push(`change:${active}`) },
    }));
  });
  await act(async () => {
    renderer.root.findByProps({ 'data-testid': 'composer-menu-dispatch' }).props.onClick();
  });
  assert.deepEqual(calls, ['close', 'change:true']);
  renderer.unmount();
});

test('an unavailable Goal member cannot enable dispatch from the menu', async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  let changed = false;
  let renderer!: ReactTestRenderer;
  await act(async () => {
    renderer = create(createElement(ComposerMenu, {
      ...baseProps,
      close: () => undefined,
      dispatchMode: {
        active: false,
        disabled: true,
        hint: 'Use a member conversation',
        onChange: () => { changed = true; },
      },
    }));
  });
  const button = renderer.root.findByProps({ 'data-testid': 'composer-menu-dispatch' });
  assert.equal(button.props.disabled, true);
  assert.equal(button.props.title, 'Use a member conversation');
  assert.equal(changed, false);
  renderer.unmount();
});

test('the plus menu can hand the draft to the Goal steward', async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  const calls: string[] = [];
  let renderer!: ReactTestRenderer;
  await act(async () => {
    renderer = create(createElement(ComposerMenu, {
      ...baseProps,
      close: () => calls.push('close'),
      onStewardDispatch: () => calls.push('steward'),
    }));
  });
  await act(async () => {
    renderer.root.findByProps({ 'data-testid': 'composer-menu-steward-dispatch' }).props.onClick();
  });
  assert.deepEqual(calls, ['close', 'steward']);
  renderer.unmount();
});

test('ordinary non-Goal composers do not show the dispatch item', async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  let renderer!: ReactTestRenderer;
  await act(async () => {
    renderer = create(createElement(ComposerMenu, { ...baseProps, close: () => undefined }));
  });
  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'composer-menu-dispatch' }).length, 0);
  renderer.unmount();
});

test('voice and controller input cannot be captured by a stale Goal dispatch mode', () => {
  assert.equal(composerSendRoute({ controllerTurn: false, voiceActive: true, dispatchActive: true }), 'voice');
  assert.equal(composerSendRoute({ controllerTurn: true, voiceActive: true, dispatchActive: true }), 'controller');
  assert.equal(composerSendRoute({ controllerTurn: false, voiceActive: false, dispatchActive: true }), 'dispatch');
  assert.equal(composerSendRoute({ controllerTurn: false, voiceActive: false, dispatchActive: false }), 'ordinary');
});
