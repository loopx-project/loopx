#!/usr/bin/env node
import { readFileSync, writeFileSync } from 'node:fs';
import { basename, dirname } from 'node:path';
const args = process.argv.slice(2);
if (args.includes('--version')) console.log('loopx ' + (process.env.FAKE_LOOPX_VERSION || '1.4.2'));
else if (args.at(-1) === 'registry') {
  const data = JSON.parse(readFileSync(args[args.indexOf('--registry') + 1], 'utf8'));
  if (data.registryResponse) {
    console.log(JSON.stringify(data.registryResponse));
    if (typeof data.registryExitCode === 'number') process.exitCode = data.registryExitCode;
  } else console.log(JSON.stringify({ ok: true, goals: data.goals }));
}
else if (args.includes('automation-cadence')) {
  const read = name => args[args.indexOf(name) + 1];
  const { cadence } = JSON.parse(readFileSync(read('--registry'), 'utf8')).goals[0];
  console.log(JSON.stringify({ ok: true, schema_version: 'automation_cadence_result_v1', goal_id: read('--goal-id'),
    agent_id: read('--agent-id'), enabled: false, min_interval_minutes: 0, pre_model_admission: 'not_qualified',
    eligibility: { eligible_now: null, next_eligible_at_ms: null }, ...cadence }));
}
else if (args.includes('bind-agent-thread')) {
  const read = name => args[args.indexOf(name) + 1];
  const registry = read('--registry');
  if (!args.includes('--execute') || read('--format') !== 'json' || read('--host-surface') !== 'workbench'
      || process.env.LOOPX_USAGE_PING !== '0' || (basename(registry) === 'registry.global.json'
        ? read('--runtime-root') !== dirname(registry) : args.includes('--runtime-root'))) process.exit(1);
  const data = JSON.parse(readFileSync(registry, 'utf8'));
  const goal = data.goals.find(g => g.id === read('--goal-id'));
  const binding = { host_surface: read('--host-surface'), thread_id: read('--thread-id'), agent_id: read('--agent-id') };
  if (goal.bindFailure) {
    console.log(JSON.stringify({ ok: true, binding: { ...binding, status: 'bound' },
      registration_readback: { verified: goal.bindFailure !== 'readback' }, global_sync: { ok: true } }));
    if (goal.bindFailure === 'exit') process.exitCode = 1;
  } else if (!goal.coordination?.registered_agents?.includes(binding.agent_id)) {
    console.log(JSON.stringify({ ok: false, error_kind: 'agent_not_registered', error: 'Unknown member' }));
    process.exitCode = 1;
  } else {
    const rows = goal.coordination.thread_agent_bindings ??= [];
    rows.push(binding);
    writeFileSync(registry, JSON.stringify(data));
    console.log(JSON.stringify({ ok: true, binding: { ...binding, status: 'bound' },
      registration_readback: { verified: true }, global_sync: { ok: true } }));
  }
}
else if (args.includes('unbind-agent-thread')) {
  const read = name => args[args.indexOf(name) + 1];
  const registry = read('--registry');
  const data = JSON.parse(readFileSync(registry, 'utf8'));
  const goal = data.goals.find(g => g.id === read('--goal-id'));
  const row = goal.attachment;
  if (!row || row.agent_id !== read('--agent-id') || row.session_id !== read('--thread-id')
      || row.host_surface !== read('--host-surface') || row.host_surface === 'agy'
      && (!args.includes('--with-agy-hooks') || args.includes('--with-agy-watchdog') !== (process.platform === 'darwin'))) process.exit(1);
  const execute = args.includes('--execute');
  const changed = !goal.released;
  if (execute) {
    goal.released = true;
    goal.calls = (goal.calls ?? 0) + 1;
    if (changed) goal.writes = (goal.writes ?? 0) + 1;
    writeFileSync(registry, JSON.stringify(data));
  }
  console.log(JSON.stringify({ ok: true, execute, dry_run: !execute, global_registry: registry, ...row,
    thread_id: row.session_id, changed, written: execute && changed,
    binding: { status: 'missing', agent_id: null, thread_id: row.session_id, host_surface: row.host_surface },
    registration_readback: { verified: true }, global_sync: { ok: true },
    antigravity_watchdog: { ok: true, operation: 'uninstall-launchd', dry_run: !execute, uninstalled: execute,
      ...(execute ? { loaded: Boolean(goal.stillLoaded) } : { exists: changed || Boolean(goal.plistLeft) }) },
    antigravity_hooks: { status: changed || goal.hookLeft ? execute ? 'retired' : 'would_retire' : 'absent' } }));
}
else if (args.includes('quota') && args.includes('status')) {
  console.log(JSON.stringify({ ok: true, groups: { eligible: [
    { goal_id: 'foreign', quota: { token_budget: 7 } },
    { goal_id: 'g', quota: { tokens_used: 80, token_budget: 320 }, project_asset: { stop_condition: 'goal_complete' } },
  ] } }));
}
else if (args.includes('run-once')) {
  if (args.includes('--execute') || args[args.indexOf('--goal-id') + 1] !== 'g-a'
      || args[args.indexOf('--agent-id') + 1] !== 'registered-agent') process.exit(1);
  const effects = { host_invoked: false, state_written: false, quota_spent: false, scheduler_acknowledged: false };
  const goal = JSON.parse(readFileSync(args[args.indexOf('--registry') + 1], 'utf8')).goals.find(item => item.id === 'g-a');
  const modeFlag = args.indexOf('--context-strategy-mode');
  if (goal?.policy?.context_strategy?.mode === 'auto' && (modeFlag < 0 || args[modeFlag + 1] !== 'off')) {
    console.log(JSON.stringify({ schema_version: 'loopx_turn_execution_v0', mode: 'run_once', ok: false,
      error_code: 'codex_role_context_strategy_incompatible', effects }));
    process.exit(1);
  }
  const effectiveLaunchConfig = goal?.effectiveLaunchConfig;
  const roleLaunchFingerprint = goal?.roleLaunchFingerprint;
  console.log(JSON.stringify({
    schema_version: 'loopx_turn_execution_v0', ok: true, dry_run: true, status: 'preview',
    codex_role_configuration: { host: 'codex-cli', execution_mode: 'isolated-headless',
      iteration_context: 'fresh', operator_input: false },
    ...(roleLaunchFingerprint ? { role_launch_fingerprint: roleLaunchFingerprint } : {}),
    ...(effectiveLaunchConfig !== undefined ? { effective_launch_config: effectiveLaunchConfig } : {}),
    effects,
    route: { would_invoke_host: true, ...(args.includes('--todo-id') ? { selected_todo_id: args[args.indexOf('--todo-id') + 1] } : {}) },
  }));
}
else {
  const goal = args[args.indexOf('--goal-id') + 1];
  if (goal === 'slow') await new Promise(r => setTimeout(r, 60000));
  if (goal === 'invalid') console.log('not JSON');
  else if (goal === 'stopped') console.log(JSON.stringify({ ok: true, goal_filter: goal, run_history: { goals: [{ id: goal, display_name: 'Stopped release review', registry_member: true, status: 'active', activation_state: 'stopped' }] }, attention_queue: { items: [] } }));
  else console.log(JSON.stringify({ ok: true, goal_filter: goal, attention_queue: { items: goal === 'missing' ? [] : [{ goal_id: goal, status: 'active_state_agent_todo', goal_channel_projection: { display_name: 'Review the integration' }, recommended_action: 'Verify the plugin', user_todos: { total_count: 0, items: [] }, agent_todos: { total_count: 2, items: [{ todo_id: 'a1', text: 'Validate the shared projection', status: 'open' }] } }] } }));
}
