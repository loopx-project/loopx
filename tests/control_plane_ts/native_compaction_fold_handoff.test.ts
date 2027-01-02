import assert from "node:assert/strict";
import test from "node:test";

import type {JsonObject} from "../../loopx/control_plane/effect_program.ts";
import {updateNativeContextLifecycle} from "../../loopx/control_plane/quota/native_context_lifecycle.ts";

test("PreCompact captures verified FoldToReceipt entries across epoch rotation and survives PostCompact -> SessionStart(compact)", () => {
  const initialState = {
    session_id: "sess-compact-1",
    cwd: "/repo",
    context_epoch: "epoch-1",
    candidate: {basis: "native_hook_assumption", capture_bytes_verified: true},
    semantic_unit_anchors: {todo_1: {todo_id: "todo_1", context_epoch: "epoch-1"}},
    semantic_unit_folds: {
      "todo_1:turn_1:cqr_1:epoch-1": {
        operator: "FoldToReceipt",
        todo_id: "todo_1",
        turn_instance_id: "turn_1",
        completion_receipt_id: "cqr_1",
        replacement_text: "Verified Todo 1 receipt: tests passed (14/14).",
        preserved_failure_facts: ["flaky-check-1"],
        preserved_open_obligations: ["follow-up-2"],
      },
      "todo_raw:turn_0:cqr_0:epoch-1": {
        operator: "KeepRaw",
        todo_id: "todo_raw",
        replacement_text: "Must never enter compaction handoff",
      },
    },
  };

  const afterPre = updateNativeContextLifecycle({
    state: initialState,
    event: {session_id: "sess-compact-1", cwd: "/repo", hook_event_name: "PreCompact"},
    new_epoch: "epoch-2",
    pages: [],
  });
  assert.equal(afterPre.context_epoch, "epoch-2");
  assert.equal("semantic_unit_folds" in afterPre, false);
  assert.equal("semantic_unit_anchors" in afterPre, false);
  const handoff = afterPre.compaction_fold_handoff as Record<string, unknown>;
  assert.ok(handoff);
  assert.equal(handoff.schema_version, "native_compaction_fold_handoff_v0");
  assert.equal(handoff.source_epoch, "epoch-1");
  assert.equal(handoff.target_epoch, "epoch-2");
  assert.equal(handoff.fold_count, 1);
  assert.equal(handoff.delivered, false);
  assert.match(String(handoff.additional_context), /Verified Todo 1 receipt/);
  assert.equal(String(handoff.additional_context).includes("Must never enter"), false);

  // PostCompact and SessionStart(compact) stay idempotent on epoch-2 and preserve handoff.
  const afterPost = updateNativeContextLifecycle({
    state: afterPre,
    event: {session_id: "sess-compact-1", cwd: "/repo", hook_event_name: "PostCompact"},
    new_epoch: "epoch-3",
    pages: [],
  });
  assert.equal(afterPost.context_epoch, "epoch-2");
  assert.deepEqual(afterPost.compaction_fold_handoff, handoff);

  const afterStartCompact = updateNativeContextLifecycle({
    state: afterPost,
    event: {session_id: "sess-compact-1", cwd: "/repo", hook_event_name: "SessionStart", source: "compact"},
    new_epoch: "epoch-4",
    pages: [],
  });
  assert.equal(afterStartCompact.context_epoch, "epoch-2");
  assert.deepEqual(afterStartCompact.compaction_fold_handoff, handoff);

  // Fresh startup SessionStart clears stale compaction handoff fail-closed.
  const afterStartup = updateNativeContextLifecycle({
    state: afterStartCompact,
    event: {session_id: "sess-compact-1", cwd: "/repo", hook_event_name: "SessionStart", source: "startup"},
    new_epoch: "epoch-5",
    pages: [],
  });
  assert.equal("compaction_fold_handoff" in afterStartup, false);
});

test("progressive-read same-epoch compaction captures handoff and only stages unseen folds on second compaction", () => {
  const s1 = updateNativeContextLifecycle({
    state: {
      session_id: "sess-prog",
      cwd: "/repo",
      context_epoch: "epoch-prog-1",
      semantic_unit_folds: {
        "todo_1:turn_1:cqr_1:epoch-prog-1": {
          operator: "FoldToReceipt",
          todo_id: "todo_1",
          replacement_text: "Todo 1 folded summary",
        },
      },
    },
    event: {session_id: "sess-prog", cwd: "/repo", hook_event_name: "PreCompact"},
    new_epoch: "epoch-unused",
    pages: [],
  });
  assert.equal(s1.context_epoch, "epoch-prog-1");
  const h1 = s1.compaction_fold_handoff as Record<string, unknown>;
  assert.equal(h1.fold_count, 1);
  assert.equal(h1.delivered, false);

  // Mark delivered; a second PreCompact with no new folds keeps delivered=true.
  const deliveredState: JsonObject = {
    ...s1,
    compaction_fold_handoff: {...h1, delivered: true},
  };
  const s2NoNew = updateNativeContextLifecycle({
    state: deliveredState,
    event: {session_id: "sess-prog", cwd: "/repo", hook_event_name: "PreCompact"},
    new_epoch: "epoch-unused-2",
    pages: [],
  });
  assert.equal((s2NoNew.compaction_fold_handoff as Record<string, unknown>).delivered, true);

  // Adding a second verified fold and compacting again stages ONLY the unseen fold.
  const withTodo2 = {
    ...deliveredState,
    semantic_unit_folds: {
      ...(deliveredState.semantic_unit_folds as Record<string, unknown>),
      "todo_2:turn_2:cqr_2:epoch-prog-1": {
        operator: "FoldToReceipt",
        todo_id: "todo_2",
        replacement_text: "Todo 2 folded summary",
      },
    },
  };
  const s3New = updateNativeContextLifecycle({
    state: withTodo2,
    event: {session_id: "sess-prog", cwd: "/repo", hook_event_name: "PreCompact"},
    new_epoch: "epoch-unused-3",
    pages: [],
  });
  const h3 = s3New.compaction_fold_handoff as Record<string, unknown>;
  assert.equal(h3.delivered, false);
  assert.equal(h3.fold_count, 1);
  assert.match(String(h3.additional_context), /Todo 2 folded summary/);
  assert.equal(String(h3.additional_context).includes("Todo 1 folded summary"), false);

  // Round 3: Mark Todo 2 delivered, then compact again with NO new folds.
  // Todo 1 must remain recognized as already delivered (no A -> B -> A loop).
  const deliveredRound2 = {
    ...s3New,
    compaction_fold_handoff: {...h3, delivered: true},
  };
  const s4NoNew = updateNativeContextLifecycle({
    state: deliveredRound2,
    event: {session_id: "sess-prog", cwd: "/repo", hook_event_name: "PreCompact"},
    new_epoch: "epoch-unused-4",
    pages: [],
  });
  assert.equal((s4NoNew.compaction_fold_handoff as Record<string, unknown>).delivered, true);

  // Round 4: Adding Todo 3 stages ONLY Todo 3 (neither Todo 1 nor Todo 2).
  const withTodo3 = {
    ...s4NoNew,
    semantic_unit_folds: {
      ...(s4NoNew.semantic_unit_folds as Record<string, unknown>),
      "todo_3:turn_3:cqr_3:epoch-prog-1": {
        operator: "FoldToReceipt",
        todo_id: "todo_3",
        turn_instance_id: "turn_3",
        completion_receipt_id: "cqr_3",
        replacement_text: "Todo 3 folded summary",
      },
    },
  };
  const s5Todo3 = updateNativeContextLifecycle({
    state: withTodo3,
    event: {session_id: "sess-prog", cwd: "/repo", hook_event_name: "PreCompact"},
    new_epoch: "epoch-unused-5",
    pages: [],
  });
  const h5 = s5Todo3.compaction_fold_handoff as Record<string, unknown>;
  assert.equal(h5.delivered, false);
  assert.equal(h5.fold_count, 1);
  assert.match(String(h5.additional_context), /Todo 3 folded summary/);
  assert.equal(String(h5.additional_context).includes("Todo 1 folded summary"), false);
  assert.equal(String(h5.additional_context).includes("Todo 2 folded summary"), false);
});

test("same-epoch compaction does not resurrect older folds evicted by the 4-fold cap", () => {
  const folds: Record<string, unknown> = {};
  for (let i = 0; i < 6; i += 1) {
    folds[`todo_${i}:t${i}:c${i}:ep`] = {
      operator: "FoldToReceipt",
      todo_id: `todo_${i}`,
      turn_instance_id: `t${i}`,
      completion_receipt_id: `c${i}`,
      replacement_text: `Summary ${i}`,
    };
  }
  const s1 = updateNativeContextLifecycle({
    state: {
      session_id: "sess-evict",
      cwd: "/repo",
      context_epoch: "ep",
      semantic_unit_folds: folds,
    },
    event: {session_id: "sess-evict", cwd: "/repo", hook_event_name: "PreCompact"},
    new_epoch: "ep-unused",
    pages: [],
  });
  const h1 = s1.compaction_fold_handoff as Record<string, unknown>;
  assert.equal(h1.fold_count, 4);
  const s2 = updateNativeContextLifecycle({
    state: {...s1, compaction_fold_handoff: {...h1, delivered: true}},
    event: {session_id: "sess-evict", cwd: "/repo", hook_event_name: "PreCompact"},
    new_epoch: "ep-unused-2",
    pages: [],
  });
  assert.equal((s2.compaction_fold_handoff as Record<string, unknown>).delivered, true);
});

test("long-lived same-epoch session never re-emits earlier folds after 70+ deliveries", () => {
  let state: Record<string, unknown> = {
    session_id: "sess-long",
    cwd: "/repo",
    context_epoch: "ep-long",
    semantic_unit_folds: {},
  };
  for (let i = 1; i <= 70; i += 1) {
    state = {
      ...state,
      semantic_unit_folds: {
        ...(state.semantic_unit_folds as Record<string, unknown>),
        [`todo_${i}:t${i}:c${i}:ep-long`]: {
          operator: "FoldToReceipt",
          todo_id: `todo_${i}`,
          turn_instance_id: `t${i}`,
          completion_receipt_id: `c${i}`,
          replacement_text: `Long-session summary ${i}`,
        },
      },
    };
    const afterPre = updateNativeContextLifecycle({
      state,
      event: {session_id: "sess-long", cwd: "/repo", hook_event_name: "PreCompact"},
      new_epoch: `ep-unused-${i}`,
      pages: [],
    });
    const handoff = afterPre.compaction_fold_handoff as Record<string, unknown>;
    assert.equal(handoff.delivered, false);
    assert.equal(handoff.fold_count, 1);
    assert.equal((handoff.folds as Record<string, unknown>[])[0]?.todo_id, `todo_${i}`);
    state = {...afterPre, compaction_fold_handoff: {...handoff, delivered: true}};
  }

  // Round 71 with no new folds must keep delivered=true and never re-emit todo_1.
  const afterIdle = updateNativeContextLifecycle({
    state,
    event: {session_id: "sess-long", cwd: "/repo", hook_event_name: "PreCompact"},
    new_epoch: "ep-unused-71",
    pages: [],
  });
  assert.equal((afterIdle.compaction_fold_handoff as Record<string, unknown>).delivered, true);
});

test("oversize structured facts report omissions without splitting Unicode or exceeding the budget", () => {
  const event = {session_id: "s", cwd: "/repo", hook_event_name: "PreCompact"};
  const folds = Object.fromEntries([0, 1, 2, 3].map(i => [String(i), {
    operator: "FoldToReceipt", todo_id: String(i),
    replacement_text: `row-${i} ` + "🌱".repeat(1500),
    preserved_open_obligations: Array(16).fill("x".repeat(256)),
    preserved_failure_facts: [`failure-${i}`],
  }]));
  const state = {...event, context_epoch: "e".repeat(4096), semantic_unit_folds: folds};
  const result = updateNativeContextLifecycle({state, event});
  const text = String((result.compaction_fold_handoff as JsonObject).additional_context);
  assert.ok(text.length <= 4096);
  assert.equal(Buffer.from(text).toString(), text);
  assert.equal(text.match(/16 omitted/g)?.length, 4);
  for (const i of [0, 1, 2, 3]) assert.ok(text.includes(`failure-${i}`));
});

test("compaction handoff bounds fold count to 4 and total additional_context to 4096 chars", () => {
  const folds: Record<string, unknown> = {};
  for (let i = 0; i < 6; i += 1) {
    folds[`todo_${i}:t:c:e1`] = {
      operator: "FoldToReceipt",
      todo_id: `todo_${i}`,
      replacement_text: `UNIT_${i} ` + "A".repeat(1800),
    };
  }
  const rotated = updateNativeContextLifecycle({
    state: {
      session_id: "sess-bound",
      cwd: "/repo",
      context_epoch: "e1",
      candidate: {capture_bytes_verified: true},
      semantic_unit_folds: folds,
    },
    event: {session_id: "sess-bound", cwd: "/repo", hook_event_name: "PreCompact"},
    new_epoch: "e2",
    pages: [],
  });
  const handoff = rotated.compaction_fold_handoff as Record<string, unknown>;
  assert.equal(handoff.fold_count, 4);
  assert.equal(String(handoff.additional_context).length <= 4096, true);
  assert.equal(String(handoff.additional_context).includes("UNIT_0"), false);
  assert.equal(String(handoff.additional_context).includes("UNIT_2"), true);
});

test("undelivered compaction handoff merges newly added folds before SessionStart(compact) without resurrecting delivered folds", () => {
  const f1 = {
    operator: "FoldToReceipt",
    todo_id: "todo_1",
    turn_instance_id: "turn_1",
    completion_receipt_id: "cqr_1",
    replacement_text: "Todo 1 already delivered",
  };
  const f2 = {
    operator: "FoldToReceipt",
    todo_id: "todo_2",
    turn_instance_id: "turn_2",
    completion_receipt_id: "cqr_2",
    replacement_text: "Todo 2 queued at PreCompact",
  };
  const f3 = {
    operator: "FoldToReceipt",
    todo_id: "todo_3",
    turn_instance_id: "turn_3",
    completion_receipt_id: "cqr_3",
    replacement_text: "Todo 3 added before SessionStart",
  };

  // Round 1 delivers todo_1.
  const r1 = updateNativeContextLifecycle({
    state: {
      session_id: "sess-undeliv",
      cwd: "/repo",
      context_epoch: "ep-1",
      semantic_unit_folds: {"todo_1:turn_1:cqr_1:ep-1": f1},
    },
    event: {session_id: "sess-undeliv", cwd: "/repo", hook_event_name: "PreCompact"},
    new_epoch: "ep-unused-1",
    pages: [],
  });
  const h1 = {...(r1.compaction_fold_handoff as Record<string, unknown>), delivered: true};

  // Round 2 PreCompact queues todo_2 (delivered=false).
  const r2Pre = updateNativeContextLifecycle({
    state: {
      ...r1,
      compaction_fold_handoff: h1,
      semantic_unit_folds: {
        "todo_1:turn_1:cqr_1:ep-1": f1,
        "todo_2:turn_2:cqr_2:ep-1": f2,
      },
    },
    event: {session_id: "sess-undeliv", cwd: "/repo", hook_event_name: "PreCompact"},
    new_epoch: "ep-unused-2",
    pages: [],
  });
  assert.deepEqual(
    ((r2Pre.compaction_fold_handoff as Record<string, unknown>).folds as Record<string, unknown>[]).map(f => f.todo_id),
    ["todo_2"],
  );

  // Before SessionStart(compact), todo_3 is also folded into semantic_unit_folds.
  const r2Start = updateNativeContextLifecycle({
    state: {
      ...r2Pre,
      semantic_unit_folds: {
        "todo_1:turn_1:cqr_1:ep-1": f1,
        "todo_2:turn_2:cqr_2:ep-1": f2,
        "todo_3:turn_3:cqr_3:ep-1": f3,
      },
    },
    event: {session_id: "sess-undeliv", cwd: "/repo", hook_event_name: "SessionStart", source: "compact"},
    new_epoch: "ep-unused-3",
    pages: [],
  });
  const h2 = r2Start.compaction_fold_handoff as Record<string, unknown>;
  assert.equal(h2.delivered, false);
  assert.deepEqual((h2.folds as Record<string, unknown>[]).map(f => f.todo_id), ["todo_2", "todo_3"]);
  assert.equal(String(h2.additional_context).includes("Todo 2 queued at PreCompact"), true);
  assert.equal(String(h2.additional_context).includes("Todo 3 added before SessionStart"), true);
  assert.equal(String(h2.additional_context).includes("Todo 1 already delivered"), false);
});

test("cross-epoch undelivered compaction handoff preserves source-epoch folds while merging post-rotation folds", () => {
  const preCompact = updateNativeContextLifecycle({
    state: {
      session_id: "sess-cross",
      cwd: "/repo",
      context_epoch: "ep-old",
      candidate: {capture_bytes_verified: true},
      semantic_unit_folds: {
        "todo_1:t1:c1:ep-old": {
          operator: "FoldToReceipt",
          todo_id: "todo_1",
          turn_instance_id: "t1",
          completion_receipt_id: "c1",
          replacement_text: "Old epoch todo_1 summary",
        },
      },
    },
    event: {session_id: "sess-cross", cwd: "/repo", hook_event_name: "PreCompact"},
    new_epoch: "ep-new",
    pages: [],
  });
  assert.equal(preCompact.context_epoch, "ep-new");
  // Simulate a fold recorded during PreCompact/PostCompact under ep-new before SessionStart(compact).
  const afterStart = updateNativeContextLifecycle({
    state: {
      ...preCompact,
      semantic_unit_folds: {
        "todo_2:t2:c2:ep-new": {
          operator: "FoldToReceipt",
          todo_id: "todo_2",
          turn_instance_id: "t2",
          completion_receipt_id: "c2",
          replacement_text: "Post-rotation todo_2 summary",
        },
      },
    },
    event: {session_id: "sess-cross", cwd: "/repo", hook_event_name: "SessionStart", source: "compact"},
    new_epoch: "ep-unused",
    pages: [],
  });
  const handoff = afterStart.compaction_fold_handoff as Record<string, unknown>;
  assert.equal(handoff.source_epoch, "ep-old");
  assert.equal(handoff.target_epoch, "ep-new");
  assert.equal(handoff.delivered, false);
  assert.deepEqual((handoff.folds as Record<string, unknown>[]).map(f => f.todo_id), ["todo_1", "todo_2"]);
  assert.equal(String(handoff.additional_context).includes("Old epoch todo_1 summary"), true);
  assert.equal(String(handoff.additional_context).includes("Post-rotation todo_2 summary"), true);
});
