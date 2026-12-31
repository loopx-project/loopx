import assert from "node:assert/strict";
import test from "node:test";

import type {JsonObject} from "../../loopx/control_plane/effect_program.ts";
import {EffectRuntimeRequestError} from "../../loopx/control_plane/effect_runtime_errors.ts";
import {
  TODO_MARKDOWN_RENDER_REQUEST_SCHEMA,
  TODO_MARKDOWN_RENDER_RESULT_SCHEMA,
  evaluateTodoMarkdownRender,
  renderTodoMarkdown,
} from "../../loopx/control_plane/todos/markdown_policy.ts";

test("renderTodoMarkdown renders detail and project-markdown views with lossless JSON and rstrip parity", () => {
  const detail = renderTodoMarkdown({
    todo_detail_projection: true,
    goal_id: "goal_alpha",
    todo: {
      text: "Verify exact detail lens",
      status: "open",
      todo_id: "todo_001",
    },
  });
  assert.match(detail, /^# LoopX Todo Detail\n\n## Read metadata/u);
  assert.match(detail, /## Original Todo\n\nVerify exact detail lens/u);
  assert.match(detail, /"todo_id": "todo_001"/u);

  const projected = renderTodoMarkdown({
    command: "project-markdown",
    ok: true,
    goal_id: "goal_alpha",
    dry_run: false,
    executed: true,
    changed: false,
    source_authority: "sqlite",
    provider_revision: 7,
    todo_count: 3,
    parse_render_parity: true,
    narrative_preserved: true,
  });
  assert.ok(!projected.endsWith("\n"), "trailing empty error line must be rstripped");
  assert.match(projected, /- ok: `True`/u);
  assert.match(projected, /- dry_run: `False`/u);
});

test("renderTodoMarkdown renders queue summary with pipe escaping, truncation marker, and thin list", () => {
  const summary = renderTodoMarkdown({
    command: "list",
    summary: true,
    goal_id: "goal_alpha",
    returned_todo_count: 1,
    matched_todo_count: 2,
    omitted_todo_count: 1,
    authority_read: {source_authority: "sqlite", provider_revision: 42},
    todo_list_summary_projection: {
      item_limit_per_role: 5,
      full_detail_cold_paths: ["loopx todo list --goal-id goal_alpha"],
      readback: "loopx todo show --todo-id todo_001",
    },
    todos: [
      {
        role: "agent",
        priority: 1,
        status: "open",
        claimed_by: null,
        title: "Handle a | b\n  multiline",
        title_truncated: true,
        todo_id: "todo_001",
      },
    ],
  });
  assert.match(summary, /\| agent \| 1 \| open \| — \| Handle a \\\| b multiline \* \| todo_001 \|/u);
  assert.match(summary, /\\\* Title truncated; the exact read retains the full requirement\./u);

  const thin = renderTodoMarkdown({
    command: "list",
    thin: true,
    goal_id: "goal_alpha",
    role: "all",
    status_filter: "open",
    todo_count: 2,
    matched_todo_count: 2,
    returned_todo_count: 2,
    omitted_todo_count: 0,
    todo_list_field_projection: {item_limit_per_role: 10, view: "thin", full_detail_cold_paths: []},
    user_todos: {count: 0},
    agent_todos: {count: 1},
    todos: [{role: "agent", status: "deferred", text: "Wait for CI", todo_id: "todo_002"}],
  });
  assert.match(thin, /- full_detail_cold_path: `todo list without --thin`/u);
  assert.match(thin, /## User Todo\n\n- none/u);
  assert.match(thin, /- \[-\] Wait for CI <!-- todo_id=todo_002 status=deferred -->/u);
});

test("renderTodoMarkdown renders error recovery, conflict diagnostics, settlement plan, and validation", () => {
  const rendered = renderTodoMarkdown(
    {
      ok: false,
      dry_run: false,
      goal_id: "goal_alpha",
      role: "agent",
      section: "Agent Todo",
      state_file: "state.md",
      changed: false,
      added: false,
      already_exists: false,
      todo_id: "todo_001",
      status: "open",
      required_capabilities: ["repo_write"],
      error: "lease mismatch",
      error_code: "todo_claim_invalid_arguments",
      handoff_mode: "hard_lease",
      current_status: "open",
      lease_owner: "agent_b",
      lease_version: 3,
      recovery: {
        action: "claim_task",
        reason: "claim before complete",
        requires_flags: ["--agent-id"],
        remove_flags: [],
        cli_args: ["todo", "claim"],
        claim: {command: "loopx todo claim", cli_args: ["todo", "claim", "--todo-id", "todo_001"], requires_flags: ["--agent-id"]},
        retry: {command: "loopx todo complete", cli_args: ["todo", "complete"]},
      },
      settlement_plan: {
        schema_version: "quota_settlement_plan_v2",
        ordered_steps: [
          {
            kind: "validation",
            precondition: "validate deliverable",
            command_condition: "todo_deliverable_complete",
            command_template: "loopx todo complete --todo-id todo_001",
          },
        ],
      },
      local_state_write_correctness: {
        schema_version: "write_correctness_v1",
        write_intent: {write_id: "w1", write_class: "todo", idempotency_key: "k1"},
        apply_result: {status: "rejected"},
      },
      validation_blocked_completion: true,
      validation: {
        command_label: "pytest",
        passed: false,
        status: "failed",
        exit_code: 1,
        summary: "1 test failed",
      },
    },
    {
      renderedRecoveryCommand: "loopx receipt read --id r1",
    },
  );
  assert.match(rendered, /- required_capabilities: `\['repo_write'\]`/u);
  assert.match(rendered, /```sh\nloopx receipt read --id r1\n```/u);
  assert.match(rendered, /```json\n\["todo", "claim"\]\n```/u);
  assert.ok(!rendered.includes("- handoff_mode:"), "claim_task + todo complete omits handoff_mode");
  assert.match(rendered, /- claim: `loopx todo claim --todo-id todo_001`/u);
  assert.match(rendered, /- lease_version: `3`/u);
  assert.match(rendered, /## Same-Turn settlement plan/u);
  assert.match(rendered, /## Local State Write Correctness/u);
  assert.match(rendered, /## Validation/u);
  assert.match(rendered, /- summary: 1 test failed/u);
});

test("lease steps use exact routed arguments without a second command source", () => {
  const payload = {
    error: "lease required", handoff_mode: "hard_lease",
    recovery: {
      reason: "inspect before retry",
      inspect: {command: "'my cli' todo list", cli_args: ["todo", "list", "--goal-id", "a b"]},
      retry: {command: "loopx todo update", cli_args: ["todo", "update", "--note", "x; echo y", ""]},
      release: {command: "loopx task-lease release"},
      claim: {command: "'unterminated", cli_args: ["todo", "claim"]},
    },
  };
  const text = renderTodoMarkdown(payload);
  assert.ok(text.includes("inspect: `'my cli' todo list --goal-id 'a b'`"));
  assert.ok(text.includes("retry: `loopx todo update --note 'x; echo y' ''`"));
  assert.ok(text.includes("release: `loopx task-lease release`"));
  assert.ok(text.includes("claim: `'unterminated`"));
});

test("archive projection includes settlement and rejects invalid input", () => {
  const result = evaluateTodoMarkdownRender({
    schema_version: TODO_MARKDOWN_RENDER_REQUEST_SCHEMA,
    payload: {
      ok: true,
      moved_count: 2,
      changed: true,
      archive_section: "Archived Done",
      active_done_before: 5,
      active_done_after: 3,
      max_active_done: 3,
    },
    settlement_progress_lines: ["- settlement: `settled`"],
  });
  assert.equal(result.schema_version, TODO_MARKDOWN_RENDER_RESULT_SCHEMA);
  assert.match(String(result.markdown), /- moved_count: `2`/u);
  assert.match(String(result.markdown), /- settlement: `settled`/u);

  assert.throws(
    () =>
      evaluateTodoMarkdownRender({
        schema_version: "wrong_schema",
        payload: {},
      }),
    EffectRuntimeRequestError,
  );
  assert.throws(
    () =>
      evaluateTodoMarkdownRender({
        schema_version: TODO_MARKDOWN_RENDER_REQUEST_SCHEMA,
        payload: "not-an-object" as unknown as JsonObject,
      }),
    EffectRuntimeRequestError,
  );
});
