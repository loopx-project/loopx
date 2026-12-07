import assert from 'node:assert/strict';
import { test } from 'node:test';
import * as React from 'react';
import { act, create, type ReactTestInstance, type ReactTestRenderer } from 'react-test-renderer';
import {
  BackupApiError,
  MAX_BACKUP_COMPARISON_BYTES,
  compareConfigurationSnapshots,
  exportConfigurationBackup,
  fetchStateRecoveryProfile,
  inspectStateBackup,
  listStateRecoveries,
  parseConfigurationSnapshotText,
  readStateRecovery,
  restoreConfigurationCheckpoint,
  uploadRecoveryInput,
} from '../src/loopx/configuration-backup';
import { LoopxBackupSettings } from '../src/components/LoopxBackupSettings';
import { t } from '../src/i18n';

(globalThis as unknown as { React: typeof React }).React = React;
const tick = () => new Promise<void>(resolve => setImmediate(resolve));

function textOf(node: ReactTestInstance | string): string {
  if (typeof node === 'string') return node;
  return node.children.map(textOf).join('');
}

const VALID_SHA = 'a'.repeat(64);
const VALID_SHA_2 = 'b'.repeat(64);
const VALID_CP_REF = 'c'.repeat(32);

function makeValidStateAudit(overrides: Record<string, unknown> = {}) {
  return {
    ok: true,
    schema_version: 'loopx_state_recovery_audit_v0',
    recovery_id: VALID_SHA,
    audit_sha256: VALID_SHA_2,
    observed_at: '2026-12-07T07:00:00Z',
    status: 'held',
    written: true,
    manifest_verified: true,
    execution_authority_granted: false,
    activation_eligible: false,
    checkpoint_ref: VALID_CP_REF,
    workspace: { isolation: 'inert', registered: false },
    backup: {
      schema_version: 'loopx_state_backup_v0',
      archive_sha256: VALID_SHA,
      external_manifest_sha256: VALID_SHA_2,
    },
    components: [
      {
        component_id: 'config.main',
        owner_kind: 'configuration',
        state: 'readable',
        reason_code: 'config_ok',
        next_action: 'retain_isolated_configuration',
        facts: {},
        dependency_ids: [],
      },
      {
        component_id: 'goal.demo',
        owner_kind: 'coordination_authority',
        state: 'readable',
        reason_code: 'authority_ok',
        next_action: 'review_goal_identity_before_adoption',
        facts: {
          goal_id: 'demo-goal',
          todo_count: 3,
          history_commits: 12,
          provider_revision: 'sqlite:rev1',
          cursor: '12',
        },
        dependency_ids: ['config.main'],
      },
    ],
    findings: [],
    summary: { readable: 2, historical_only: 0, unknown: 0 },
    measurements: {
      archive_bytes: 4096,
      regular_file_bytes: 8192,
      archive_processing_ms: 15,
      owner_read_ms: 4,
    },
    ...overrides,
  };
}

test('configuration-backup client covers export, compare, two-step restore, and strict size/JSON guards', async () => {
  const saved = globalThis.fetch;
  const calls: Array<{ url: string; method: string; body: unknown; auth: string | null }> = [];
  try {
    globalThis.fetch = async (input, init) => {
      const url = String(input);
      const method = init?.method ?? 'GET';
      const headers = new Headers(init?.headers);
      const body = typeof init?.body === 'string' ? JSON.parse(init.body) : init?.body;
      calls.push({ url, method, body, auth: headers.get('authorization') });

      if (url.endsWith('/api/loopx/api/chat/configuration-backup/export')) {
        return Response.json({
          ok: true,
          status: 'exported',
          goal_count: 1,
          machine_configuration_present: true,
          sha256: VALID_SHA,
          backup: { sha256: VALID_SHA, goals: { 'demo-goal': {} } },
        });
      }
      if (url.endsWith('/api/loopx/api/chat/configuration-backup/compare')) {
        return Response.json({
          ok: true,
          status: 'compared',
          before_sha256: VALID_SHA,
          after_sha256: VALID_SHA_2,
          before_goal_ids: ['demo-goal'],
          after_goal_ids: ['demo-goal', 'second-goal'],
          only_in_before: [],
          only_in_after: ['second-goal'],
          before_machine_configuration_present: true,
          after_machine_configuration_present: true,
          change_count: 1,
          changes: [{ path: 'goals.second-goal', before_present: false, after_present: true, after: { enabled: true } }],
        });
      }
      if (url.endsWith('/api/loopx/api/chat/configuration-backup/restore')) {
        const req = body as { execute: boolean; expected_sha256: string };
        return Response.json({
          ok: true,
          status: req.execute ? 'restored' : 'preview',
          goal_count: 1,
          machine_configuration_present: true,
          sha256: req.expected_sha256,
          ...(req.execute ? { checkpoint_ref: VALID_CP_REF } : {}),
        });
      }
      throw new Error(`unexpected ${method} ${url}`);
    };

    const exported = await exportConfigurationBackup('secret-tok', ['demo-goal']);
    assert.equal(exported.goal_count, 1);
    assert.equal(calls[0]!.auth, 'Bearer secret-tok');
    assert.deepEqual(calls[0]!.body, { goal_ids: ['demo-goal'] });

    const compared = await compareConfigurationSnapshots('secret-tok', { sha256: VALID_SHA }, { sha256: VALID_SHA_2 });
    assert.equal(compared.change_count, 1);
    assert.deepEqual(compared.only_in_after, ['second-goal']);

    const preview = await restoreConfigurationCheckpoint('secret-tok', exported.backup, false);
    assert.equal(preview.status, 'preview');
    assert.deepEqual(calls[2]!.body, { backup: exported.backup, expected_sha256: VALID_SHA, execute: false });

    const restored = await restoreConfigurationCheckpoint('secret-tok', exported.backup, true);
    assert.equal(restored.status, 'restored');
    assert.equal(restored.checkpoint_ref, VALID_CP_REF);

    assert.throws(() => parseConfigurationSnapshotText('[]'), BackupApiError);
    assert.throws(() => parseConfigurationSnapshotText('"str"'), BackupApiError);
    assert.deepEqual(parseConfigurationSnapshotText('{"a":1}'), { a: 1 });

    // Oversized comparison is rejected client-side before any network call.
    const huge = { blob: 'x'.repeat(MAX_BACKUP_COMPARISON_BYTES + 10) };
    await assert.rejects(
      () => compareConfigurationSnapshots('secret-tok', huge, {}),
      (err: unknown) => err instanceof BackupApiError && err.errorCode === 'comparison_size_exceeded',
    );
  } finally {
    globalThis.fetch = saved;
  }
});

test('state-recovery client validates profile, binary upload, and single-owner TS audit contract', async () => {
  const saved = globalThis.fetch;
  try {
    globalThis.fetch = async (input, init) => {
      const url = String(input);
      const headers = new Headers(init?.headers);
      if (url.endsWith('/api/loopx/api/chat/state-recovery/profile')) {
        return Response.json({ ok: true, supported: true, activation_available: false });
      }
      if (url.endsWith('/api/loopx/api/chat/state-recovery/archive')) {
        assert.equal(headers.get('content-type'), 'application/octet-stream');
        return Response.json({ input_ref: `archive:${VALID_CP_REF}`, checkpoint_ref: VALID_CP_REF });
      }
      if (url.endsWith('/api/loopx/api/chat/state-recovery/verify')) {
        return Response.json(makeValidStateAudit());
      }
      if (url.endsWith('/api/loopx/api/chat/state-recovery/read')) {
        return Response.json(makeValidStateAudit({ historical_readback: true }));
      }
      if (url.endsWith('/api/loopx/api/chat/state-recovery')) {
        return Response.json({
          items: [{ checkpoint_ref: VALID_CP_REF, available: true, observed_at: '2026-12-07T07:00:00Z', summary: { readable: 2, historical_only: 0, unknown: 0 } }],
          has_more: false,
        });
      }
      throw new Error(`unexpected ${url}`);
    };

    const profile = await fetchStateRecoveryProfile('tok');
    assert.equal(profile.supported, true);
    assert.equal(profile.activation_available, false);

    const uploaded = await uploadRecoveryInput('tok', new Blob(['tar-bytes']), 'archive');
    assert.equal(uploaded.checkpoint_ref, VALID_CP_REF);

    const audit = await inspectStateBackup('tok', `archive:${VALID_CP_REF}`, `manifest:${VALID_CP_REF}`);
    assert.equal(audit.summary.readable, 2);
    assert.equal(audit.execution_authority_granted, false);

    const readback = await readStateRecovery('tok', VALID_CP_REF);
    assert.equal(readback.historical_readback, true);

    const listed = await listStateRecoveries('tok');
    assert.equal(listed.items.length, 1);

    // Reject forged/malformed audit that claims activation_eligible=true or invalid checkpoint_ref.
    globalThis.fetch = async () => Response.json(makeValidStateAudit({ activation_eligible: true }));
    await assert.rejects(() => inspectStateBackup('tok', `archive:${VALID_CP_REF}`, `manifest:${VALID_CP_REF}`));

    globalThis.fetch = async () => Response.json(makeValidStateAudit({ checkpoint_ref: 'bad-ref' }));
    await assert.rejects(
      () => readStateRecovery('tok', VALID_CP_REF),
      (err: unknown) => err instanceof BackupApiError && err.errorCode === 'recovery_checkpoint_ref_invalid',
    );
  } finally {
    globalThis.fetch = saved;
  }
});

test('LoopxBackupSettings renders snapshot export/restore, core-down alert, and state archive inspection', async () => {
  const savedFetch = globalThis.fetch;
  const savedCreateObjectURL = URL.createObjectURL;
  const savedRevokeObjectURL = URL.revokeObjectURL;
  const savedDocument = (globalThis as { document?: unknown }).document;
  let downloadedName = '';
  let restoreExecuted = false;

  (URL as { createObjectURL: (b: Blob) => string }).createObjectURL = () => 'blob:mock';
  (URL as { revokeObjectURL: (u: string) => void }).revokeObjectURL = () => {};
  (globalThis as { document?: unknown }).document = {
    createElement: () => ({
      href: '',
      set download(v: string) { downloadedName = v; },
      click() {},
    }),
  };

  let renderer: ReactTestRenderer | null = null;
  try {
    globalThis.fetch = async (input, init) => {
      const url = String(input);
      if (url.endsWith('/api/loopx/api/chat/configuration-backup/export')) {
        return Response.json({
          ok: true,
          status: 'exported',
          goal_count: 2,
          machine_configuration_present: true,
          sha256: VALID_SHA,
          backup: { sha256: VALID_SHA, goals: {} },
        });
      }
      if (url.endsWith('/api/loopx/api/chat/configuration-backup/restore')) {
        const body = JSON.parse(String(init?.body ?? '{}')) as { execute: boolean };
        restoreExecuted = body.execute;
        return Response.json({
          ok: true,
          status: body.execute ? 'restored' : 'preview',
          goal_count: 2,
          machine_configuration_present: true,
          sha256: VALID_SHA,
          ...(body.execute ? { checkpoint_ref: VALID_CP_REF } : {}),
        });
      }
      if (url.endsWith('/api/loopx/api/chat/state-recovery/profile')) {
        return Response.json({ ok: true, supported: true, activation_available: false });
      }
      if (url.endsWith('/api/loopx/api/chat/state-recovery')) {
        return Response.json({
          items: [{
            checkpoint_ref: VALID_CP_REF,
            available: true,
            observed_at: '2026-12-07T07:00:00Z',
            summary: { readable: 2, historical_only: 0, unknown: 0 },
          }],
          has_more: false,
        });
      }
      if (url.endsWith('/api/loopx/api/chat/state-recovery/read')) {
        return Response.json(makeValidStateAudit({ historical_readback: true }));
      }
      throw new Error(`unexpected ${url}`);
    };

    const goals = [
      {
        goalId: 'alpha-goal',
        title: 'Alpha Goal',
        activationState: 'active' as const,
        parentGoalId: null,
        summary: '',
        attentionCount: 0,
        statusWord: 'quiet' as const,
      },
    ];

    await act(async () => {
      renderer = create(React.createElement(LoopxBackupSettings, {
        token: 'tok',
        goals: goals as never,
        failed: false,
      }));
      await tick();
    });

    // Click download button.
    const downloadBtn = renderer!.root.findAllByType('button')
      .find(btn => textOf(btn) === t('loopx.backup.download'));
    assert.ok(downloadBtn, 'download button should render');
    await act(async () => {
      downloadBtn.props.onClick();
      await tick();
    });
    assert.equal(downloadedName, 'loopx-configuration-backup.json');
    assert.ok(textOf(renderer!.root).includes(t('loopx.backup.statusVerified')));

    // Upload a JSON file -> preview -> confirm restore.
    const fileInput = renderer!.root.findAllByType('input')
      .find(input => input.props['aria-label'] === t('loopx.backup.restoreChoose'));
    assert.ok(fileInput, 'restore file input should render');
    await act(async () => {
      fileInput.props.onChange({
        currentTarget: {
          files: [{ text: async () => JSON.stringify({ sha256: VALID_SHA, goals: {} }) }],
          value: '',
        },
      });
      await tick();
    });
    assert.equal(restoreExecuted, false);

    const confirmBtn = renderer!.root.findAllByType('button')
      .find(btn => textOf(btn) === t('loopx.backup.restoreConfirm'));
    assert.ok(confirmBtn, 'restore confirm button should appear after preview');
    await act(async () => {
      confirmBtn.props.onClick();
      await tick();
    });
    assert.equal(restoreExecuted, true);
    assert.ok(textOf(renderer!.root).includes(t('loopx.backup.statusRestored')));

    // Switch to Full archive inspection tab and load previous inspections + read report.
    const stateTab = renderer!.root.findAllByType('button')
      .find(btn => btn.props.role === 'tab' && textOf(btn) === t('loopx.backup.mode.state'));
    assert.ok(stateTab, 'state recovery tab should render');
    await act(async () => {
      stateTab.props.onClick();
      await tick();
    });

    const historyBtn = renderer!.root.findAllByType('button')
      .find(btn => textOf(btn) === t('loopx.backup.stateHistory'));
    assert.ok(historyBtn);
    await act(async () => {
      historyBtn.props.onClick();
      await tick();
    });
    const loadBtn = renderer!.root.findAllByType('button')
      .find(btn => textOf(btn) === t('loopx.backup.stateHistoryLoad'));
    assert.ok(loadBtn, 'previous inspection read button should appear');
    await act(async () => {
      loadBtn.props.onClick();
      await tick();
    });
    const renderedText = textOf(renderer!.root);
    assert.ok(renderedText.includes(t('loopx.backup.stateStatusHistorical')));
    assert.ok(renderedText.includes('demo-goal'));
    assert.ok(renderedText.includes(t('loopx.backup.owner.coordination_authority')));
  } finally {
    (renderer as ReactTestRenderer | null)?.unmount();
    globalThis.fetch = savedFetch;
    (URL as { createObjectURL: typeof URL.createObjectURL }).createObjectURL = savedCreateObjectURL;
    (URL as { revokeObjectURL: typeof URL.revokeObjectURL }).revokeObjectURL = savedRevokeObjectURL;
    (globalThis as { document?: unknown }).document = savedDocument;
  }
});

test('LoopxBackupSettings surfaces Core-down warning and unsupported state-recovery profile honestly', async () => {
  const savedFetch = globalThis.fetch;
  let renderer: ReactTestRenderer | null = null;
  try {
    globalThis.fetch = async (input) => {
      const url = String(input);
      if (url.endsWith('/api/loopx/api/chat/state-recovery/profile')) {
        return Response.json({ ok: true, supported: false, activation_available: false });
      }
      throw new Error(`unexpected ${url}`);
    };

    await act(async () => {
      renderer = create(React.createElement(LoopxBackupSettings, {
        token: 'tok',
        goals: [],
        failed: true,
      }));
      await tick();
    });
    assert.ok(textOf(renderer!.root).includes(t('loopx.backup.coreDown')));

    // Re-render with core up, switch to state tab -> unsupported notice appears cleanly.
    await act(async () => {
      renderer!.update(React.createElement(LoopxBackupSettings, {
        token: 'tok',
        goals: [],
        failed: false,
      }));
      await tick();
    });
    const stateTab = renderer!.root.findAllByType('button')
      .find(btn => btn.props.role === 'tab' && textOf(btn) === t('loopx.backup.mode.state'));
    await act(async () => {
      stateTab!.props.onClick();
      await tick();
    });
    assert.ok(textOf(renderer!.root).includes(t('loopx.backup.stateUnsupported')));
  } finally {
    (renderer as ReactTestRenderer | null)?.unmount();
    globalThis.fetch = savedFetch;
  }
});
