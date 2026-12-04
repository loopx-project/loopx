import assert from "node:assert/strict";
import {openWorkspacePage} from "./scenario-context.mjs";

// The packaged form and ordinary Goal Chat run in the browser. The local CLI
// catalog and Session readback have independent values at the HTTP boundary.
export const grokModelSelectionScenario = {
  id: "grok-model-selection",
  async run({browser, collectCoverage, url}) {
    const creations = [];
    const observedSessions = [];
    const project = {project_ref: "a8c302bde619", title: "Catalog workspace", grant: "workspace_read"};
    const catalogRequests = [];
    let catalog = "signed-out";
    const agent = {agent_id: "grok", display_name: "Grok Build", adapter_kind: "oar_runtime", oar_runtime_id: "grok",
      available: true, streaming: true, resume: true, interrupt: true};
    const context = await openWorkspacePage(browser, url, {
      apiOptions: {runtimeAgents: [agent]}, collectCoverage,
      beforeGoto: async (_api, page) => {
        await page.route("**/api/chat/projects", route => route.fulfill({json: {ok: true, projects: [project]}}));
        await page.route("**/api/chat/sessions/*/oar-status", route => {
          const sessionId = new URL(route.request().url()).pathname.split("/")[4];
          observedSessions.push(sessionId);
          return route.fulfill({json: {ok: true, session_id: sessionId, observation: {kind: "idle"}}});
        });
        await page.route("**/api/chat/agent-model-options", route => {
          const request = route.request().postDataJSON();
          assert.equal(request.agent_id, agent.agent_id);
          catalogRequests.push(request);
          if (catalog === "signed-out") {
            return route.fulfill({status: 424, json: {ok: false, error_code: "authentication_required",
              error: "Sign in to the local Grok CLI and retry."}});
          }
          const options = catalog === "empty" ? [] : [
            {value: "grok-default", label: "Default model", reasoning_efforts: []},
            {value: "grok-reasoning", label: "Reasoning model", reasoning_efforts: ["low", "high"]},
          ];
          return route.fulfill({json: {ok: true, schema_version: "loopx_chat_agent_model_options_v1",
            agent_id: agent.agent_id, oar_runtime_id: agent.oar_runtime_id, supported: options.length > 0,
            model: {id: "model", label: "Model", selected: options[0]?.value ?? null, options}}});
        });
        await page.route("**/api/chat/sessions", route => {
          if (route.request().method() !== "POST") return route.fallback();
          const body = route.request().postDataJSON();
          if (body.agent_id !== agent.agent_id) return route.fallback();
          const runtime = page.__loopxRuntime;
          const id = "grok-creation-session";
          const existing = body.mode === "resume_latest" ? runtime.sessions.get(id) : null;
          const session = existing ?? {
            session_id: id, agent_id: agent.agent_id, goal_id: body.goal_id, adapter_kind: agent.adapter_kind,
            channel_id: `goal.${body.goal_id}`, model_settings_supported: false,
            requested_agent_model_id: body.agent_model_id, requested_agent_reasoning_effort: body.agent_reasoning_effort,
            agent_model_id: "observed-runtime-model", agent_reasoning_effort: "observed-effort",
            status: "ready", active_turn_id: null, last_error_code: null, resumable: true,
            created_at: "2026-08-13T01:00:00Z", updated_at: "2026-08-13T01:00:00Z",
          };
          if (!existing) {
            creations.push(body);
            runtime.sessions.set(id, session);
            runtime.messages.set(id, []);
          }
          return route.fulfill({status: existing ? 200 : 201, json: {ok: true, session_id: id,
            agent_id: agent.agent_id, goal_id: body.goal_id, resumed: Boolean(existing), session}});
        });
      },
    });
    const {page} = context;
    try {
      await page.locator(".personal-goal-link").first().click();
      await page.getByRole("navigation", {name: "Goal 视图"}).getByRole("button", {name: /^(Chat|对话)$/}).click();
      await page.getByRole("combobox", {name: "选择聊天 Runtime"}).click();
      await page.getByRole("option", {name: "Grok Build", exact: true}).click();
      const menu = page.locator(".personal-chat-model-menu");
      const summary = menu.locator("summary");
      const model = menu.getByRole("combobox", {name: "选择模型"});
      const effort = menu.getByRole("combobox", {name: "选择思考深度"});
      await summary.click();
      await menu.getByRole("alert").filter({hasText: "Sign in to the local Grok CLI"}).waitFor();
      assert.equal(await model.count(), 0);
      catalog = "empty";
      await menu.getByRole("button", {name: "配置读取失败，重试", exact: true}).click();
      await menu.getByText("执行器未提供可选模型与思考深度").waitFor();
      assert.equal(await model.count(), 0);
      assert.equal(await effort.count(), 0);
      catalog = "available";
      await summary.click();
      await summary.click();
      await model.click();
      await page.getByRole("option", {name: "Reasoning model", exact: true}).click();
      await effort.click();
      await page.getByRole("option", {name: "high", exact: true}).click();
      assert.deepEqual(observedSessions, [], "An unopened executor must not inspect another executor’s session");
      assert.equal(creations.length, 0, "Reading the catalog and choosing settings must not open Grok");
      assert.doesNotMatch(await summary.innerText(), /grok-reasoning|high/);
      await page.getByLabel("向 LoopX 发送消息").fill("确认首次发送的设置");
      await page.getByRole("button", {name: "发送", exact: true}).click();
      await summary.filter({hasText: "observed-runtime-model"}).waitFor();
      assert.match(await summary.innerText(), /observed-effort/);
      assert.doesNotMatch(await summary.innerText(), /grok-reasoning|high/);
      assert.equal(creations.length, 1);
      assert.equal(creations[0].agent_model_id, "grok-reasoning");
      assert.equal(creations[0].agent_reasoning_effort, "high");
      if (!(await menu.evaluate(node => node.open))) await summary.click();
      const status = menu.getByRole("region", {name: "OAR 会话状态"});
      await status.getByText("空闲", {exact: true}).waitFor();
      assert.deepEqual([...new Set(observedSessions)], ["grok-creation-session"]);
      assert.ok(catalogRequests.length > 0);
      assert.ok(catalogRequests.every(request => request.goal_id === creations[0].goal_id && !request.project_ref));

      await page.locator(".personal-manager-link").click();
      await page.getByRole("navigation", {name: "管家视图"}).getByRole("button", {name: /^(Chat|对话)$/}).click();
      await page.getByRole("combobox", {name: "范围", exact: true}).click();
      await page.getByRole("option", {name: project.title, exact: true}).click();
      await page.getByRole("combobox", {name: "选择聊天 Runtime"}).click();
      await page.getByRole("option", {name: "Grok Build", exact: true}).click();
      if (!(await menu.evaluate(node => node.open))) await summary.click();
      await model.waitFor();
      assert.equal(catalogRequests.at(-1).project_ref, project.project_ref);
      assert.ok(!catalogRequests.at(-1).goal_id);
      return {coverageEntries: context.coverageEntries,
        note: "Ordinary Grok Chat preserves unavailable and empty discovery, creation choices, and independent native Session readback."};
    } finally {
      await context.close();
    }
  },
};
