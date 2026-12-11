import { test } from 'node:test';
import assert from 'node:assert/strict';
import {
  externalPreview,
  isApprovedExternalPreview,
  isLoopbackPreviewOrigin,
} from '../src/preview-notes.js';

test('loopback standalone dev servers are approved while same-origin and credentialed URLs fail closed', () => {
  const appOrigin = 'http://127.0.0.1:4800';
  assert.equal(isLoopbackPreviewOrigin('http://127.0.0.1:5173/'), true);
  assert.equal(isLoopbackPreviewOrigin('http://localhost:3000/app'), true);
  assert.equal(isLoopbackPreviewOrigin('https://127.0.0.1:8443/'), true);
  assert.equal(isLoopbackPreviewOrigin('https://example.com/'), false);

  assert.equal(isApprovedExternalPreview('http://127.0.0.1:5173/', appOrigin), true);
  assert.equal(isApprovedExternalPreview('http://localhost:3000/page', appOrigin), true);
  assert.throws(() => externalPreview('http://127.0.0.1:4800/same', appOrigin));
  assert.throws(() => externalPreview('http://user:pass@127.0.0.1:5173/', appOrigin));
});

test('non-loopback preview origins require explicit daemon approval matching CSP frame-src', () => {
  const appOrigin = 'http://100.64.0.5:4800';
  const policy = {
    loopback: true,
    previewPort: 4801,
    allowedOrigins: ['https://preview.dev.example:8443'],
  };

  assert.equal(isApprovedExternalPreview('http://100.64.0.5:4801/api/threads/t1/files/index.html', appOrigin, policy), true);
  assert.equal(isApprovedExternalPreview('https://preview.dev.example:8443/app', appOrigin, policy), true);
  assert.equal(isApprovedExternalPreview('https://unapproved.example/app', appOrigin, policy), false);
  assert.equal(isApprovedExternalPreview('https://unapproved.example/app', appOrigin, null), false);
});
