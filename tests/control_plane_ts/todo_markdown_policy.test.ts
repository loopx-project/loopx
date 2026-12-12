import assert from "node:assert/strict";
import test from "node:test";

import {
  dispatchTodoMarkdownRender,
  renderTodoMarkdown,
} from "../../loopx/control_plane/todos/markdown_policy.ts";

test("renders thin todo list, queue summary table, and projection receipts", () => {
  const thin = renderTodoMarkdown({
    command: "list",
    thin: true,
    goal_id: "g-demo",
    role: "agent",
    status_filter: "open",
    todo_count: 2,
    matched_todo_count: 2,
    returned_todo_count: 2,
    omitted_todo_count: 0,
    todo_list_field_projection: {
      item_limit_per_role: 5,
      view: "thin",
      full_detail_cold_paths: ["loopx todo list --goal-id g-demo"],
    },
    agent_todos: {},
    todos: [
      {role: "agent", status: "deferred", text: "Wait for merge", todo_id: "todo_1"},
      {role: "agent", status: "done", text: "Ship slice", todo_id: "todo_2", claimed_by: "agent-a"},
    ],
  });
  assert.match(thin, /- \[-\] Wait for merge <!-- todo_id=todo_1 status=deferred -->/);
  assert.match(thin, /- \[x\] Ship slice <!-- todo_id=todo_2 status=done claimed_by=agent-a -->/);

  const summary = renderTodoMarkdown({
    command: "list",
    summary: true,
    goal_id: "g-demo",
    returned_todo_count: 1,
    matched_todo_count: 1,
    omitted_todo_count: 0,
    todo_list_summary_projection: {
      item_limit_per_role: 10,
      full_detail_cold_paths: ["loopx todo show --todo-id todo_1"],
      readback: "exact",
    },
    authority_read: {source_authority: "sqlite", provider_revision: "rev-1"},
    todos: [
      {role: "agent", priority: "P0", status: "open", claimed_by: null, title: "A | B", todo_id: "todo_1", title_truncated: true},
    ],
  });
  assert.match(summary, /\| agent \| P0 \| open \| — \| A \\\| B \* \| todo_1 \|/);
  assert.match(summary, /\\\* Title truncated/);
});

test("renders lease recovery with shlex-joined commands and same-turn settlement plan", () => {
  const rendered = dispatchTodoMarkdownRender({
    payload: {
      ok: false,
      dry_run: false,
      goal_id: "g-demo",
      role: "agent",
      section: "Agent Todo",
      state_file: "state.md",
      handoff_mode: "hard_lease",
      error: "lease required",
      error_code: "todo_claim_invalid_arguments",
      recovery: {
        action: "claim_task",
        reason: "claim before complete",
        requires_flags: ["--agent-id"],
        remove_flags: [],
        cli_args: ["todo", "claim", "--todo-id", "todo_1"],
        retry: {
          command: "loopx old",
          cli_args: ["todo", "complete", "--todo-id", "todo_1"],
        },
      },
      settlement_plan: {
        schema_version: "quota_settlement_plan_v2",
        ordered_steps: [
          {
            kind: "durable_writeback",
            precondition: "after validation",
            command_condition: "validated",
            command_template: "loopx refresh-state",
          },
        ],
      },
    },
    rendered_recovery_command: "loopx todo show --todo-id todo_1",
  });
  assert.match(rendered, /Read the original operation receipt:/);
  assert.match(rendered, /\["todo", "claim", "--todo-id", "todo_1"\]/);
  assert.match(rendered, /- retry: `loopx todo complete --todo-id todo_1`/);
  assert.doesNotMatch(rendered, /- handoff_mode:/);
  assert.match(rendered, /## Same-Turn settlement plan/);
  assert.match(rendered, /command \(validated\): `loopx refresh-state`/);
});
