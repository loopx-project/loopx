import assert from 'node:assert/strict';
import { test } from 'node:test';
import type { GoalBinding } from '../src/loopx/launch.js';
import { isExternalAppDrivenSession } from '../src/components/AgentInstallRecovery.js';
import { externalThreadRow, sanitizeSidebarTitle } from '../src/sidebar.js';

const agyGuide = {
  name: 'Antigravity',
  install: 'curl -fsSL https://example.com/install.sh | sh',
  verify: 'agy --version',
  docs: 'https://example.com/docs',
};

test('isExternalAppDrivenSession distinguishes active macOS Antigravity App threads from missing CLI drafts', () => {
  const agyAgent = {
    id: 'agy',
    adapter: 'agy',
    available: false,
    externalApp: true,
    capabilities: { cliInstall: agyGuide } as any,
  };
  const agyCoreThread = {
    agent: 'agy',
    origin: null as 'app' | 'cli' | null,
    loopx: {
      goalId: 'sample-project-maintenance', goalAgentId: 'agy', managedAgentId: null, goalInstanceId: null,
      workspace: 'project', permission: 'read_only', basis: 'core', goalTitle: 'Maintenance',
    } satisfies GoalBinding,
    loopxInfo: { goalId: 'sample-project-maintenance', goalTitle: '示例项目质量与维护', basis: 'core' as const, source: 'agy' },
  };

  // Active Antigravity App session suppresses the false "missing agy" error banner.
  assert.equal(isExternalAppDrivenSession(agyCoreThread, agyAgent, null), true);
  assert.equal(isExternalAppDrivenSession({ ...agyCoreThread, loopxInfo: null }, agyAgent, null), true);
  assert.equal(isExternalAppDrivenSession({ ...agyCoreThread, loopx: null }, agyAgent, null), true);
  assert.equal(isExternalAppDrivenSession({ agent: 'agy', origin: 'app' }, agyAgent, null), true);
  assert.equal(isExternalAppDrivenSession({ agent: 'agy', origin: 'app' }, { ...agyAgent, externalApp: false }, null), true);

  for (const origin of ['app', null] as const) {
    for (const phase of ['reading', 'releasing', 'activating', 'completed'] as const) {
      const transferred = {
        ...agyCoreThread,
        origin,
        loopx: {
          ...agyCoreThread.loopx,
          handoff: {
            phase,
            source: { goalId: agyCoreThread.loopx.goalId, agentId: agyCoreThread.loopx.goalAgentId, goalInstanceId: null },
            model: 'codex',
            effort: 'medium',
          },
        },
      };
      assert.equal(isExternalAppDrivenSession(transferred, agyAgent, null), false);
    }
  }

  // Explicit CLI-origin session keeps full CLI recovery even when the same host also has an App store.
  assert.equal(isExternalAppDrivenSession({ agent: 'agy', origin: 'cli' }, agyAgent, null), false);
  assert.equal(
    isExternalAppDrivenSession({ ...agyCoreThread, origin: 'cli' }, agyAgent, null),
    false,
  );
  // Unknown origin without per-session Core App binding also keeps CLI recovery (host-level externalApp alone is not enough).
  assert.equal(isExternalAppDrivenSession({ agent: 'agy', origin: null }, agyAgent, null), false);
  // Unknown origin with Core binding on a host without an external App store keeps CLI recovery.
  assert.equal(isExternalAppDrivenSession(agyCoreThread, { ...agyAgent, externalApp: false }, null), false);

  // Starting a brand-new draft in Workbench still requires agy CLI -> keep full install recovery banner.
  assert.equal(isExternalAppDrivenSession(null, agyAgent, null), false);

  // An active install draft keeps the install recovery banner visible.
  assert.equal(isExternalAppDrivenSession(agyCoreThread, agyAgent, { agent: 'agy' }), false);

  // Custom configured executable that went missing is a real broken path -> never hide recovery banner.
  const brokenCustomAgy = {
    ...agyAgent,
    capabilities: { cliInstall: { name: 'Antigravity', configuredExecutable: '/missing/agy' } } as any,
  };
  assert.equal(isExternalAppDrivenSession(agyCoreThread, brokenCustomAgy, null), false);

  // Non-app agy session when no external App is detected still shows CLI install recovery.
  assert.equal(
    isExternalAppDrivenSession({ agent: 'agy', origin: 'cli' }, { ...agyAgent, externalApp: false }, null),
    false,
  );
});

test('sanitizeSidebarTitle and externalThreadRow replace bare braces and guided JSON envelopes with human titles', () => {
  assert.equal(
    sanitizeSidebarTitle('{', { goalTitle: '示例项目质量与维护', fallback: 'loopx' }),
    '示例项目质量与维护',
  );
  assert.equal(sanitizeSidebarTitle('{', { fallback: 'loopx' }), 'loopx');
  assert.equal(
    sanitizeSidebarTitle('{"ok":true,"schema_version":"loopx_start_goal_guided_v0","goal_id":"g-1","goal":{"title":"Workbench Polish"}}'),
    'Workbench Polish',
  );
  assert.equal(sanitizeSidebarTitle('正常人类会话标题'), '正常人类会话标题');

  const row = externalThreadRow({
    agent: 'codex',
    sessionId: 'sess-1',
    cwd: '/workspace/loopx',
    title: '{"ok":true,"schema_version":"loopx_start_goal_guided_v0","goal_id":"g-1"}',
    updatedAt: '2026-12-11T16:00:00Z',
    loopx: {
      goalId: 'g-1',
      goalTitle: '示例项目质量与维护',
      basis: 'content',
      source: 'activation',
    },
  });
  assert.equal(row.title, '示例项目质量与维护');
});
