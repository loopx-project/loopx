import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { RootsDialog } from '../src/components/Projects.js';
import { DirectoryPicker } from '../src/components/DirectoryPicker.js';
import { Api } from '../src/api.js';

const api = new Api('test-token');
const roots = [{ path: '/home/test/code', removable: true }];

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
