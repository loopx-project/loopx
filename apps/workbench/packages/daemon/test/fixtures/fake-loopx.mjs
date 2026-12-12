#!/usr/bin/env node
import { readFileSync } from 'node:fs';
const args = process.argv.slice(2);
if (args.includes('--version')) console.log('loopx ' + (process.env.FAKE_LOOPX_VERSION || '1.4.2'));
else if (args.at(-1) === 'registry') console.log(JSON.stringify({ ok: true, goals: JSON.parse(readFileSync(args[args.indexOf('--registry') + 1], 'utf8')).goals }));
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
  console.log(JSON.stringify({
    schema_version: 'loopx_turn_execution_v0', ok: true, dry_run: true, status: 'preview',
    codex_role_configuration: { host: 'codex-cli', execution_mode: 'isolated-headless',
      iteration_context: 'fresh', operator_input: false },
    effects,
    route: { would_invoke_host: true },
  }));
}
else {
  const goal = args[args.indexOf('--goal-id') + 1];
  if (goal === 'slow') await new Promise(r => setTimeout(r, 60000));
  if (goal === 'invalid') console.log('not JSON');
  else if (goal === 'stopped') console.log(JSON.stringify({ ok: true, goal_filter: goal, run_history: { goals: [{ id: goal, display_name: 'Stopped release review', registry_member: true, status: 'active', activation_state: 'stopped' }] }, attention_queue: { items: [] } }));
  else console.log(JSON.stringify({ ok: true, goal_filter: goal, attention_queue: { items: goal === 'missing' ? [] : [{ goal_id: goal, status: 'active_state_agent_todo', goal_channel_projection: { display_name: 'Review the integration' }, recommended_action: 'Verify the plugin', user_todos: { total_count: 0, items: [] }, agent_todos: { total_count: 2, items: [{ todo_id: 'a1', text: 'Validate the shared projection', status: 'open' }] } }] } }));
}
