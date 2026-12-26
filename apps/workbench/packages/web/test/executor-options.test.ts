import { test } from 'node:test';
import assert from 'node:assert/strict';
import { executorStatus, stewardExecutorCatalog, validateStewardPool } from '../src/loopx/executor-model.js';

test('executor status classifies capability rows without agent-name branches', () => {
  assert.equal(executorStatus({ available: true }), 'available');
  assert.equal(executorStatus({ available: false, unavailable_reason: 'oar_read_only_unavailable' }), 'restricted');
  assert.equal(executorStatus({ available: false, unavailable_reason: 'executable_not_found' }), 'uninstalled');
  assert.equal(executorStatus({ available: false, unavailable_reason: 'api_key_not_set' }), 'unconfigured');
  assert.equal(executorStatus({ available: false, unavailable_reason: 'antigravity_unavailable' }), 'unavailable');
  assert.equal(executorStatus({ available: false, unavailable_reason: null }), 'unavailable');
});

test('steward pool validation mirrors the core namespace contract', () => {
  assert.equal(validateStewardPool(['codex'], 'codex', 'preferred'), null);
  assert.equal(validateStewardPool([], 'codex', 'pinned'), null);
  assert.equal(validateStewardPool([], 'codex', 'flexible'), 'poolEmpty');
  assert.equal(validateStewardPool(['antigravity'], 'codex', 'flexible'), 'poolMissingPrimary');
  assert.equal(validateStewardPool(['codex', 'antigravity'], 'codex', 'flexible'), null);
});

test('steward executor catalog reads the vocabulary core publishes', () => {
  const catalog = stewardExecutorCatalog({
    capability_catalog: {
      capabilities: [{
        machine_namespace: 'steward_executor',
        configuration_editor: {
          fields: [
            { key: 'executor_endpoint', options: ['antigravity', 'codex', 'dsh'] },
            { key: 'selection_policy', options: ['preferred', 'pinned', 'flexible'] },
          ],
        },
      }],
    },
  });
  assert.deepEqual(catalog.endpointOptions, ['antigravity', 'codex', 'dsh']);
  assert.deepEqual(catalog.policyOptions, ['preferred', 'pinned', 'flexible']);
  assert.deepEqual(stewardExecutorCatalog({ capability_catalog: null }), { endpointOptions: [], policyOptions: [] });
  assert.deepEqual(stewardExecutorCatalog({}), { endpointOptions: [], policyOptions: [] });
});
