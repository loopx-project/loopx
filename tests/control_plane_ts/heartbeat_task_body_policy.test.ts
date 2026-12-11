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
  renderArkManagedAgentGoalTaskBody,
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
  selectAndRenderTaskBody,
  selectTaskBodyMode,
  truncateByCodePoints,
  unicodeCodePointLength,
  unicodeCodePointSlice,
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
  assert.ok(brief.includes("Brief detail:\n`loopx heartbeat-prompt --compact --goal-id loopx-stage1b-fixture`."));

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

  const ark = renderArkManagedAgentGoalTaskBody(baseRenderParams);
  assert.ok(ark.includes("in one Goal activation."));
  assert.ok(ark.includes("Complete Goal only on"));
});

test("selectTaskBodyMode and selectAndRenderTaskBody route all runtime profiles", () => {
  assert.deepEqual(selectTaskBodyMode({runtime_profile: "antigravity_app", thin: true}), {
    mode: "thin",
    antigravity_app: true,
    native_goal_host: false,
  });
  assert.deepEqual(selectTaskBodyMode({runtime_profile: "codex_app_heartbeat", compact: true}), {
    mode: "compact",
    antigravity_app: false,
    native_goal_host: false,
  });
  assert.deepEqual(selectTaskBodyMode({runtime_profile: "claude_code", thin: true}), {
    mode: "visible_goal",
    antigravity_app: false,
    native_goal_host: true,
  });
  assert.deepEqual(selectTaskBodyMode({runtime_profile: "ark_managed_agent_goal"}), {
    mode: "ark_managed_agent_goal",
    antigravity_app: false,
    native_goal_host: true,
  });
  assert.deepEqual(selectTaskBodyMode({visible_goal_host: "traex-cli"}), {
    mode: "traex_visible_goal",
    antigravity_app: false,
    native_goal_host: true,
  });

  const claudeResult = selectAndRenderTaskBody({
    ...baseRenderParams,
    runtime_profile: "claude_code",
    fine_grained: true,
  });
  assert.equal(claudeResult.mode, "visible_goal");
  assert.equal(claudeResult.budget_mode, "visible_goal");
  assert.equal(claudeResult.native_goal_host, true);
  assert.ok(String(claudeResult.task_body).endsWith(`\n\n${fineGrainedTurnRulePointer}`));

  const agyResult = selectAndRenderTaskBody({
    ...baseRenderParams,
    runtime_profile: "antigravity_app",
    full: true,
    turn_instance_id: "2026-12-11T16:00:00Z",
  });
  assert.equal(agyResult.mode, "full");
  assert.equal(agyResult.antigravity_app, true);
  assert.ok(String(agyResult.task_body).includes("LOOPX_TURN=2026-12-11T16:00:00Z"));
  assert.ok(String(agyResult.task_body).includes("For accountable delivery, execute"));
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

test("Unicode code-point counting and slicing never split supplementary-plane surrogates", () => {
  const emojiCjk = "推进🚀目标𠮷验证";
  // UTF-16 length is 10 because 🚀 and 𠮷 are surrogate pairs; Python len() is 8.
  assert.equal(emojiCjk.length, 10);
  assert.equal(unicodeCodePointLength(emojiCjk), 8);
  assert.equal(unicodeCodePointSlice(emojiCjk, 0, 3), "推进🚀");
  assert.equal(unicodeCodePointSlice(emojiCjk, 0, 6), "推进🚀目标𠮷");
  assert.equal(truncateByCodePoints(emojiCjk, 6), "推进🚀目标𠮷");
  assert.equal(truncateByCodePoints(emojiCjk, 5, "…"), "推进🚀目…");
  assert.equal(truncateByCodePoints("a\u{20BB7}b", 2), "a\u{20BB7}");

  const rendered = selectAndRenderTaskBody({
    ...baseRenderParams,
    runtime_profile: "codex_app_heartbeat",
    thin: true,
    agent_scope_instruction: `Scope: ${emojiCjk}`,
    max_scope_code_points: 13,
  });
  assert.ok(String(rendered.task_body).includes("Scope: 推进🚀目标𠮷"));
  assert.ok(!String(rendered.task_body).includes("验证"));
  assert.equal(rendered.char_count, Array.from(String(rendered.task_body)).length);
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

test("heartbeat.task_body.evaluate fails closed on unsupported or missing action", async () => {
  assert.throws(
    () => evaluateHeartbeatTaskBody({action: "unknown_action"}),
    /unsupported heartbeat\.task_body\.evaluate action: unknown_action/,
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
  const ok = await dispatchEffectRuntimeMethod(handlers, "heartbeat.task_body.evaluate", {
    action: "measure_code_points",
    text: "a🚀𠮷b",
  }) as Record<string, unknown>;
  assert.equal(ok.result, 4);
});
