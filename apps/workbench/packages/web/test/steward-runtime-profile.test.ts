import assert from 'node:assert/strict';
import { test } from 'node:test';
import { ManagerError, setStewardRuntimeProfile } from '../src/loopx/manager.js';

const json = (value: unknown, init?: ResponseInit) => new Response(JSON.stringify(value), init);

function installFetch(handler: (url: string, init?: RequestInit) => Promise<Response> | Response) {
  const previous = globalThis.fetch;
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    return handler(url, init);
  }) as typeof fetch;
  return () => { globalThis.fetch = previous; };
}

test('setStewardRuntimeProfile throws ManagerError when apply returns no receipt (never discards null)', async () => {
  const restore = installFetch(url => {
    if (url.includes('/app-steward')) return json({ ok: true, binding_id: null, session_id: null });
    if (url.includes('/preview')) return json({ plan_revision: 'plan-1', current_revision: 'rev-1' });
    if (url.includes('/apply')) return json({ ok: true }); // no transaction/rollback/status
    return json({});
  });
  try {
    await assert.rejects(
      () => setStewardRuntimeProfile('tok', 'restricted'),
      (cause: unknown) => cause instanceof ManagerError
        && cause.code === 'manager_runtime_profile_apply_unconfirmed'
        && cause.status === 502,
    );
  } finally {
    restore();
  }
});

test('setStewardRuntimeProfile throws when preview yields no plan revision', async () => {
  const restore = installFetch(url => {
    if (url.includes('/app-steward')) return json({ ok: true, binding_id: null, session_id: null });
    // No plan_revision means applyMachineNamespace cannot build an expected revision.
    if (url.includes('/preview')) return json({ current_revision: 'rev-1' });
    return json({ transaction_id: 'tx-should-not-be-used' });
  });
  try {
    await assert.rejects(
      () => setStewardRuntimeProfile('tok', 'trusted_owner'),
      (cause: unknown) => cause instanceof ManagerError
        && cause.code === 'manager_runtime_profile_apply_unconfirmed',
    );
  } finally {
    restore();
  }
});

test('setStewardRuntimeProfile resolves on a transaction receipt and forwards the abort signal', async () => {
  let appliedSignal: AbortSignal | null | undefined;
  const restore = installFetch((url, init) => {
    if (url.includes('/app-steward')) return json({ ok: true, binding_id: null, session_id: null });
    if (url.includes('/preview')) return json({ plan_revision: 'plan-1' });
    if (url.includes('/apply')) {
      appliedSignal = init?.signal;
      return json({ transaction_id: 'tx-ok' });
    }
    return json({});
  });
  const controller = new AbortController();
  try {
    await setStewardRuntimeProfile('tok', 'restricted', controller.signal);
    assert.equal(appliedSignal, controller.signal, 'the caller signal reaches the apply call');
  } finally {
    restore();
  }
});
