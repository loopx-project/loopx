import assert from "node:assert/strict";
import test from "node:test";

import {
  createEffectRuntimeHandlers,
  dispatchEffectRuntimeMethod,
} from "../../loopx/control_plane/effect_runtime_handlers.ts";
import {
  bindExactTurnSettlementTaskBody,
  evaluateHeartbeatTaskBody,
  fineGrainedTurnRulePointer,
  pythonSplitLines,
  renderBriefHeartbeatTaskBody,
  renderCompactHeartbeatTaskBody,
  renderCompactPolicyTail,
  renderHeartbeatGeneratorInputsMarkdown,
  renderHeartbeatPromptErrorMarkdown,
  renderHeartbeatPromptMarkdown,
  renderHeartbeatTaskBody,
  renderObservedAppWake,
  renderThinHeartbeatTaskBody,
  renderTraexVisibleGoalTaskBody,
  renderVisibleGoalTaskBody,
} from "../../loopx/control_plane/heartbeat/task_body_policy.ts";

const handlers = createEffectRuntimeHandlers({
  fingerprint: "heartbeat-task-body-test",
  requestShutdown: () => undefined,
});

const baseRenderParams = {
  goal_id: "loopx-stage1b-fixture",
  active_state: "/fixture/ACTIVE_GOAL_STATE.md",
  cli_preflight: "command -v loopx >/dev/null",
  pr_review_pre_quota_command: "loopx heartbeat-prequota -g loopx-stage1b-fixture -a agent-a",
  quota_guard_command: "loopx quota should-run --goal-id loopx-stage1b-fixture",
  quota_spend_command: "loopx quota spend-slot --goal-id loopx-stage1b-fixture",
  refresh_state_command: "loopx refresh-state --goal-id loopx-stage1b-fixture",
  progress_refresh_state_command: "loopx refresh-state --goal-id loopx-stage1b-fixture --classification delivery",
  material_queue_rule: "Do not consume the learning material queue unless the user explicitly asks.",
  permission_rule: "Reuse existing authorization for the current action; ask only for missing necessary authority.",
  cli_bin: "loopx",
  agent_scope_instruction: "Equal peer `agent-a` (peer_v1); scope: TS migration.",
  expanded_prompt_command: "loopx heartbeat-prompt --full --goal-id loopx-stage1b-fixture",
  compact_prompt_command: "loopx heartbeat-prompt --compact --goal-id loopx-stage1b-fixture",
  brief_prompt_command: "loopx heartbeat-prompt --brief --goal-id loopx-stage1b-fixture",
  thin_prompt_command: "loopx heartbeat-prompt --thin --goal-id loopx-stage1b-fixture",
};

test("the ordinary App guard carries the current rule once, including on resume", () => {
  const rule = "Only update the assigned fixture.";
  const guard = baseRenderParams.quota_guard_command + ' --heartbeat-guidance=\'{"permission_rule":"' + rule + '"}\'';
  for (const render of [renderHeartbeatTaskBody, renderCompactHeartbeatTaskBody,
    renderBriefHeartbeatTaskBody, renderThinHeartbeatTaskBody]) {
    const params = {...baseRenderParams, permission_rule: rule, quota_guard_command: guard, rules_in_guard: true};
    const body = render(params);
    assert.equal(body.split(rule).length, 2);
    assert.ok(body.includes("Apply --heartbeat-guidance"));
    assert.ok(body.includes("No learning queue unless asked."));
    assert.ok(render({...baseRenderParams, permission_rule: rule}).includes(rule));
    assert.equal(render({...params, resumed_codex_session: true}).split(rule).length, 2);
  }
});

test("renders all heartbeat and visible-goal modes cleanly", () => {
  const full = renderHeartbeatTaskBody(baseRenderParams);
  assert.ok(full.includes("Advance `loopx-stage1b-fixture` using `/fixture/ACTIVE_GOAL_STATE.md`."));
  assert.ok(full.includes("No learning queue unless asked."));
  assert.ok(full.includes("automation_update"));

  const fullAntigravity = renderHeartbeatTaskBody({...baseRenderParams, antigravity_app: true});
  assert.ok(fullAntigravity.includes("DurationSeconds=max(180, interval*60)"));
  assert.ok(!fullAntigravity.includes("automation_update"));

  const compact = renderCompactHeartbeatTaskBody(baseRenderParams);
  assert.ok(compact.includes("Detail: `loopx heartbeat-prompt --full --goal-id loopx-stage1b-fixture`."));

  const brief = renderBriefHeartbeatTaskBody(baseRenderParams);
  assert.ok(brief.includes("Detail: `loopx heartbeat-prompt --compact --goal-id loopx-stage1b-fixture`."));

  const thin = renderThinHeartbeatTaskBody(baseRenderParams);
  assert.ok(thin.includes("P0 blocked: admitted P1/P2; no wait spend."));

  const thinResumed = renderThinHeartbeatTaskBody({
    ...baseRenderParams,
    resumed_codex_session: true,
  });
  assert.ok(thinResumed.includes("Resume `loopx-stage1b-fixture` through this Turn's captured decision."));

  const visible = renderVisibleGoalTaskBody(baseRenderParams);
  assert.ok(visible.includes("in visible Codex `/goal`"));
  assert.ok(visible.includes("update_goal"));

  const visibleCaptured = renderVisibleGoalTaskBody({...baseRenderParams, captured_context: true});
  assert.ok(visibleCaptured.includes("`loopx-stage1b-fixture`: registered active state;"));
  assert.ok(visibleCaptured.includes("update_goal(status=blocked)"));

  const traex = renderTraexVisibleGoalTaskBody(baseRenderParams);
  assert.ok(traex.includes("in this visible\nTraeX `/goal` task"));
  assert.ok(traex.includes("Scheduled/quotes/tools/peers"));
  assert.ok(!traex.includes("Heartbeat/quotes/tools/peers"));
  assert.ok(fineGrainedTurnRulePointer.includes("Fine-grained mode:"));
});

test("exact turn settlement binding preserves literal replacement on POSIX and Windows", () => {
  const posixBody = renderThinHeartbeatTaskBody(baseRenderParams);
  const boundPosix = bindExactTurnSettlementTaskBody(posixBody, "turn-$&-$$-2026");
  assert.ok(boundPosix.includes("LOOPX_TURN=turn-$&-$$-2026"));
  assert.ok(!boundPosix.includes("LOOPX_TURN=<current_time_iso>"));
  assert.ok(!boundPosix.includes("Per wake, replace `<current_time_iso>` once."));

  const winBody = '```sh\n$LOOPX_TURN = "<current_time_iso>"\nloopx quota should-run\n```';
  const boundWin = bindExactTurnSettlementTaskBody(winBody, "2026-12-11T00:00:00Z", {
    windowsHost: true,
  });
  assert.ok(boundWin.includes('$LOOPX_TURN = "2026-12-11T00:00:00Z"'));
  assert.equal(bindExactTurnSettlementTaskBody(winBody, null), winBody);
});

test("supplementary-plane Unicode characters render without surrogate corruption", () => {
  const emojiCjk = "推进🚀目标𠮷验证";
  // UTF-16 length is 10 because 🚀 and 𠮷 are surrogate pairs; Python len() is 8.
  assert.equal(emojiCjk.length, 10);
  assert.equal(Array.from(emojiCjk).length, 8);

  const rendered = renderThinHeartbeatTaskBody({
    ...baseRenderParams,
    agent_scope_instruction: `Scope: ${emojiCjk}`,
  });
  assert.ok(rendered.includes(`Scope: ${emojiCjk}`));

  const wake = renderObservedAppWake({
    goal_id: "g-unicode-🚀",
    agent_id: "peer-𠮷",
    agent_scopes: [`${emojiCjk}!.?`],
    quota_guard_command: "loopx quota should-run --goal-id g-unicode",
    material_queue_rule: "Custom queue rule.",
    permission_rule: "Custom permission rule.",
  });
  assert.ok(wake.includes(`scope: ${emojiCjk}.`));
});

test("thin diagnostics share only an exact active state in the opening line", () => {
  const state = "project name/目标/state.md";
  const task_body = renderThinHeartbeatTaskBody({...baseRenderParams, active_state: state});
  const payload = {
    ok: true, thin: true, goal_id: baseRenderParams.goal_id,
    active_state: state, resolved_active_state: state, task_body,
  };
  const md = renderHeartbeatPromptMarkdown(payload);
  assert.ok(md.includes(task_body));
  assert.equal(md.split(state).length - 1, 1);
  assert.ok(md.includes("active_state = resolved_active_state: in task body (first line)"));
  for (const change of [
    {ok: false}, {thin: false}, {goal_id: "other"}, {task_body: "note\n" + task_body},
    {task_body: task_body.replace(state, state + ".old")}, {resolved_active_state: state + ".old"},
  ]) {
    const details = renderHeartbeatGeneratorInputsMarkdown({...payload, ...change});
    assert.ok(details.includes("`" + state + "`"));
  }
});

test("regeneration hints never hide differing routes or ambiguous substitutions", () => {
  const route = " --registry " + "/fixture".repeat(16);
  const payload = {
    ...baseRenderParams, ok: true, compact: true, thin: false, brief: false,
    compact_prompt_command: baseRenderParams.compact_prompt_command.replace("loopx ", "loopx" + route + " "),
    thin_prompt_command: baseRenderParams.thin_prompt_command.replace("loopx ", "loopx" + route + " "),
    interface_budget: {mode: "compact"},
  };
  const render = renderHeartbeatGeneratorInputsMarkdown;
  const {thin_prompt_command: thin, compact_prompt_command: compact} = payload;
  assert.ok(render(payload).includes("- thin_prompt_command: in `compact_prompt_command`"));
  for (const command of [
    thin.replace("/fixture", "/other"),
    thin + " --decision-output-root '/another path'",
    thin + " --context-delivery off",
    thin + " --context-delivery auto --delta-delivery off",
  ]) {
    const details = render({...payload, thin_prompt_command: command});
    assert.ok(details.includes("- thin_prompt_command: `" + command + "`"));
  }
  for (const change of [{ok: false}, {compact: false}, {interface_budget: {mode: "visible_goal"}}]) {
    assert.ok(render({...payload, ...change}).includes("- thin_prompt_command: `" + thin + "`"));
  }
  for (const extra of [" --agent-scope 'try heartbeat-prompt --compact now'", " --agent-scope 'a\nb'"]) {
    const details = render({...payload, compact_prompt_command: compact + extra, thin_prompt_command: thin + extra});
    assert.ok(details.includes("- thin_prompt_command: `" + thin + extra + "`"));
  }
});

test("observed app wake and markdown renderers match Python formatting", () => {
  const wake = renderObservedAppWake({
    goal_id: "g-wake",
    agent_id: "peer-1",
    agent_scopes: ["CJK作用域🚀.", "second lane!"],
    cli_bin: "loopx",
    quota_guard_command: "loopx quota should-run --goal-id g-wake",
    pr_review_pre_quota_command: null,
    material_queue_rule: "Custom queue rule.",
    permission_rule: "Custom permission rule.",
  });
  assert.ok(wake.includes("Resume `g-wake` under the unchanged wake rules."));
  assert.ok(wake.includes("scope: CJK作用域🚀.; second lane."));
  assert.ok(wake.includes("Custom queue rule. Custom permission rule."));

  const md = renderHeartbeatPromptMarkdown({
    ok: true,
    goal_id: "g-md",
    active_state: "/same/state.md",
    active_state_source: "explicit",
    resolved_active_state: "/same/state.md",
    compact: false,
    brief: false,
    thin: true,
    cli_bin: "loopx",
    agent_id: "agent-a",
    agent_model: "peer_v1",
    agent_role: "peer-agent",
    agent_scopes: ["scope 'quoted'", "CJK🚀"],
    thin_prompt_command: "loopx heartbeat-prompt --thin",
    quota_guard_command: "loopx quota should-run",
    quota_spend_command: "loopx quota spend-slot",
    cli_preflight: "command -v loopx",
    runtime_profile: "antigravity_app",
    interface_budget: {
      mode: "thin",
      budget_char_count: 100,
      max_chars: 5100,
      within_budget: true,
    },
    task_body: "line 1\nloopx quota should-run\nline 3",
  });
  assert.ok(md.includes("Copy this thin task body into a Antigravity App heartbeat automation."));
  assert.ok(md.includes("- active_state = resolved_active_state: `/same/state.md`"));
  assert.ok(md.includes(`- agent_scopes: \`["scope 'quoted'", 'CJK🚀']\``));
  assert.ok(md.includes("- quota_guard_command: in task body"));
  assert.ok(md.includes("within_budget=`True`"));

  const errMd = renderHeartbeatPromptErrorMarkdown({
    ok: false,
    goal_id: "g-err",
    error: "",
  });
  assert.ok(errMd.includes("unknown heartbeat-prompt generation error"));
  assert.ok(renderHeartbeatGeneratorInputsMarkdown({}).includes("mode=`None`"));
  assert.deepEqual(pythonSplitLines("a\r\nb\nc\n"), ["a", "b", "c"]);
  assert.equal(renderCompactPolicyTail("Custom", "CustomPerm"), "Custom CustomPerm");
});

test("heartbeat.task_body.evaluate fails closed on unsupported, retired, or missing action", async () => {
  assert.throws(
    () => evaluateHeartbeatTaskBody({action: "unknown_action"}),
    /unsupported heartbeat\.task_body\.evaluate action: unknown_action/,
  );
  assert.throws(
    () => evaluateHeartbeatTaskBody({action: "select_and_render_task_body"}),
    /unsupported heartbeat\.task_body\.evaluate action: select_and_render_task_body/,
  );
  assert.throws(
    () => evaluateHeartbeatTaskBody({}),
    /action must be a non-empty string/,
  );
  await assert.rejects(
    dispatchEffectRuntimeMethod(handlers, "heartbeat.task_body.evaluate", {
      action: "does_not_exist",
    }),
    /unsupported heartbeat\.task_body\.evaluate action/,
  );
  await assert.rejects(
    dispatchEffectRuntimeMethod(handlers, "heartbeat.task_body.evaluate", {
      action: "select_and_render_task_body",
    }),
    /unsupported heartbeat\.task_body\.evaluate action: select_and_render_task_body/,
  );
  const ok = await dispatchEffectRuntimeMethod(handlers, "heartbeat.task_body.evaluate", {
    action: "render_compact_policy_tail",
    material_queue_rule: "Custom queue.",
    permission_rule: "Custom perm.",
  }) as Record<string, unknown>;
  assert.equal(ok.result, "Custom queue. Custom perm.");
});
