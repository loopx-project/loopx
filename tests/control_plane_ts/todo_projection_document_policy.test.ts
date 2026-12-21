import assert from "node:assert/strict";
import test from "node:test";

import type {JsonObject} from "../../loopx/control_plane/effect_program.ts";
import {EffectRuntimeRequestError} from "../../loopx/control_plane/effect_runtime_errors.ts";
import {createEffectRuntimeHandlers} from "../../loopx/control_plane/effect_runtime_handlers.ts";
import {
  TODO_PROJECTION_DOCUMENT_POLICY_REQUEST_SCHEMA,
  TODO_PROJECTION_DOCUMENT_POLICY_RESULT_SCHEMA,
  TODO_PROJECTION_SECTION_SCHEMA_VERSION,
  activeReferencedTodoIds,
  compactRecordForBoundedActiveViewWithOmissions,
  evaluateTodoProjectionDocumentPolicy,
  extractFrontmatterGoalId,
  formatSqliteActiveOmissionPointerComment,
  formatSqliteArchivePointerComment,
  inspectTodoSectionProjectionRegions,
  isSqliteArchiveSummaryPointer,
  recoveredTodoProjectionSkeleton,
  selectBoundedActiveRoleRecords,
} from "../../loopx/control_plane/todos/projection_document_policy.ts";

test("archive pointer formatting and recognition cover current, legacy, and invalid pointers", () => {
  const comment = formatSqliteArchivePointerComment({
    archivedCount: 4,
    activeDoneOmitted: 2,
    activeFieldsOmitted: 1,
    omittedFields: ["text", "evidence"],
    omittedTodoIds: ["todo_alpha"],
    goalId: "goal_1",
  });
  assert.equal(isSqliteArchiveSummaryPointer(comment, "goal_1"), true);
  assert.equal(isSqliteArchiveSummaryPointer(comment, "goal_other"), false);
  assert.equal(
    isSqliteArchiveSummaryPointer(
      '<!-- loopx:todo-archive-pointer authority=sqlite_v0 archived_count=3 active_done_omitted=1 query="loopx todo list --include-archived" -->',
      "goal_1",
    ),
    true,
  );
  assert.equal(
    isSqliteArchiveSummaryPointer(
      '<!-- loopx:todo-archive-pointer authority=sqlite_v0 archived_count=-1 active_done_omitted=0 query="loopx todo list --include-archived" -->',
      "goal_1",
    ),
    false,
  );

  const omission = formatSqliteActiveOmissionPointerComment({
    goalId: "goal_1",
    role: "agent",
    todoId: "todo_alpha",
    omittedFields: ["text", "evidence"],
  });
  assert.match(omission, /scope=active_todo goal_id=goal_1 role=agent todo_id=todo_alpha omitted_fields=text,evidence/u);
});

test("bounded active-view selection preserves tail done items and referenced resume_when targets", () => {
  const refs = activeReferencedTodoIds([
    {resume_when: "todo_done:todo_d1; pr_merged:42, todo_done:todo_d2"},
  ]);
  assert.deepEqual(refs, ["todo_d1", "todo_d2"]);

  const records: JsonObject[] = [
    {todo_id: "todo_d1", status: "done"},
    {todo_id: "todo_d2", status: "done"},
    {todo_id: "todo_d3", status: "done"},
    {todo_id: "todo_d4", status: "done"},
    {todo_id: "todo_open", status: "open"},
  ];
  const {selected, omittedDone} = selectBoundedActiveRoleRecords(records, new Set(["todo_d1"]), 1);
  assert.equal(omittedDone, 2);
  assert.deepEqual(
    selected.map((r) => r.todo_id),
    ["todo_d1", "todo_d4", "todo_open"],
  );
});

test("compactRecordForBoundedActiveViewWithOmissions omits prose/scopes and truncates long text with priority parsing", () => {
  const {compacted, omittedFields} = compactRecordForBoundedActiveViewWithOmissions({
    todo_id: "todo_1",
    status: "open",
    text: "[P0] " + "word ".repeat(50),
    note: "short active note",
    evidence: "detailed evidence",
    required_write_scopes: ["a".repeat(70), "b".repeat(70)],
  });
  assert.equal(compacted.note, "short active note");
  assert.equal(compacted.evidence, undefined);
  assert.equal(compacted.required_write_scopes, undefined);
  assert.equal(compacted.priority, "P0");
  assert.ok(String(compacted.text).endsWith("..."));
  assert.deepEqual(omittedFields, ["text", "evidence", "required_write_scopes"]);
});

test("frontmatter goal_id extraction, recovery skeleton, marker inspection, and runtime dispatch", async () => {
  assert.equal(extractFrontmatterGoalId('---\ngoal_id: "goal-42"\n---\n# Title\n'), "goal-42");
  assert.equal(extractFrontmatterGoalId("# No frontmatter\n"), null);
  assert.match(recoveredTodoProjectionSkeleton("goal-42"), /goal_id: "goal-42"/u);

  const inspected = inspectTodoSectionProjectionRegions([
    {
      role: "agent",
      lines: [
        `<!-- loopx:todo-section-projection-v0 role=agent provider_revision=rev-7 records_sha256=${"a".repeat(64)} -->\n`,
        '<!-- loopx:todo-archive-pointer authority=sqlite_v0 scope=active_todo goal_id=goal-42 role=agent todo_id=todo_1 omitted_fields=text,evidence query="loopx todo list --goal-id goal-42 --todo-id todo_1" -->\n',
      ],
    },
  ]);
  assert.equal(inspected.schema_version, TODO_PROJECTION_SECTION_SCHEMA_VERSION);
  assert.equal(inspected.section_count, 1);
  assert.equal(inspected.active_fields_omitted, 1);

  const handlers = createEffectRuntimeHandlers({
    fingerprint: "synthetic",
    requestShutdown() {},
  });
  const handler = handlers.get("todo.projection_document.evaluate");
  assert.ok(handler, "todo.projection_document.evaluate handler must be registered");
  const resp = (await handler({
    schema_version: TODO_PROJECTION_DOCUMENT_POLICY_REQUEST_SCHEMA,
    operation: "extract_frontmatter_goal_id",
    markdown: "---\nadapter_id: goal_abc\n---\n",
  })) as JsonObject;
  assert.equal(resp.schema_version, TODO_PROJECTION_DOCUMENT_POLICY_RESULT_SCHEMA);
  assert.equal(resp.result, "goal_abc");

  const batchResp = (await handler({
    schema_version: TODO_PROJECTION_DOCUMENT_POLICY_REQUEST_SCHEMA,
    operation: "project_bounded_active_role",
    goal_id: "goal_abc",
    role: "agent",
    referenced_ids: [],
    records: [
      {todo_id: "todo_short", status: "open", done: false, archive_state: "active", text: "Short task"},
      {
        todo_id: "todo_long",
        status: "open",
        done: false,
        archive_state: "active",
        text: "[P1] " + "detail ".repeat(40),
        evidence: "full evidence",
      },
    ],
  })) as JsonObject;
  const batchResult = batchResp.result as JsonObject;
  assert.equal((batchResult.selected as JsonObject[]).length, 2);
  assert.equal(batchResult.omitted_done, 0);
  assert.deepEqual(batchResult.omitted_entries, [
    {
      todo_id: "todo_long",
      role: "agent",
      omitted_fields: ["text", "evidence"],
      query: "loopx todo list --goal-id goal_abc --todo-id todo_long",
    },
  ]);
  assert.equal((batchResult.pointer_comments as string[]).length, 1);

  assert.throws(
    () =>
      evaluateTodoProjectionDocumentPolicy({
        schema_version: "wrong_schema",
        operation: "recovered_skeleton",
      }),
    EffectRuntimeRequestError,
  );
});

test("extractFrontmatterGoalId splits on Python splitlines separators including U+2028 and U+0085", () => {
  for (const sep of ["\n", "\u2028", "\u0085"]) {
    const md = `---\nstatus: active${sep}goal_id: test-goal\nadapter_id: other-adapter\n---\n\n# Goal\n`;
    assert.equal(extractFrontmatterGoalId(md), "test-goal", `sep=${JSON.stringify(sep)}`);
  }
});
