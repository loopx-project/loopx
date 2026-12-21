import assert from "node:assert/strict";
import test from "node:test";

import {
  ARCHITECTURE_BOUNDARIES_SCHEMA_VERSION,
  parseArchitectureBoundaryDeclaration,
} from "../../loopx/control_plane/capabilities/sdlc_anti_entropy_manifests.ts";
import {
  assessAntiGamingRedLine,
  classifyDiffFilePath,
  classifyDiffScope,
  evaluateOwnerBoundarySignals,
  parseDiffFileEntries,
  type NormalizedDiffFile,
} from "../../loopx/control_plane/capabilities/sdlc_anti_entropy_diff_signals.ts";

const boundaries = parseArchitectureBoundaryDeclaration({
  schema_version: ARCHITECTURE_BOUNDARIES_SCHEMA_VERSION,
  project: "loopx",
  domains: [
    {
      id: "lark-runtime",
      canonical_owner_paths: ["packages/loopx-lark/", "loopx/extensions/lark/"],
      parallel_overlap_patterns: [
        "apps/workbench/packages/daemon/src/lark/**",
        "apps/workbench/packages/daemon/src/feishu-*.ts",
      ],
    },
  ],
  never_cut_paths: [
    "loopx/control_plane/quota/",
    "loopx/control_plane/capabilities/",
  ],
});

function file(
  path: string,
  overrides: Partial<NormalizedDiffFile> = {},
): NormalizedDiffFile {
  return {
    path,
    status: "modified",
    previous_path: null,
    additions: 1,
    deletions: 0,
    added_lines: [],
    deleted_lines: [],
    patch_lines: null,
    ...overrides,
  };
}

test("diff file parser validates schema and normalizes defaults", () => {
  const parsed = parseDiffFileEntries([
    { path: "src/a.ts", additions: 3, deletions: 1 },
    {
      path: "src/new.ts",
      status: "renamed",
      previous_path: "src/old.ts",
      additions: 2,
      deletions: 2,
      added_lines: ["+added"],
      deleted_lines: ["-removed"],
      patch_lines: ["--- a/src/old.ts", "+++ b/src/new.ts", "-removed", "+added"],
    },
  ]);
  assert.equal(parsed.length, 2);
  assert.equal(parsed[0]?.status, "modified");
  assert.equal(parsed[0]?.previous_path, null);
  assert.deepEqual(parsed[0]?.added_lines, []);
  assert.equal(parsed[1]?.previous_path, "src/old.ts");
  assert.deepEqual(parsed[1]?.patch_lines, [
    "--- a/src/old.ts",
    "+++ b/src/new.ts",
    "-removed",
    "+added",
  ]);

  assert.throws(() => parseDiffFileEntries("nope"), /files must be an array/);
  assert.throws(
    () => parseDiffFileEntries([{ path: "/abs/a.ts", additions: 1, deletions: 0 }]),
    /must be repository-relative/,
  );
  assert.throws(
    () => parseDiffFileEntries([{ path: "a/*.ts", additions: 1, deletions: 0 }]),
    /must be a concrete repository path/,
  );
  assert.throws(
    () => parseDiffFileEntries([{ path: "src/a.ts", additions: -1, deletions: 0 }]),
    /non-negative integer/,
  );
  assert.throws(
    () =>
      parseDiffFileEntries([
        { path: "src/new.ts", status: "renamed", additions: 1, deletions: 0 },
      ]),
    /renamed file requires previous_path/,
  );
  assert.throws(
    () =>
      parseDiffFileEntries([
        { path: "src/a.ts", additions: 1, deletions: 0, extra: true },
      ]),
    /files\[0\]\.extra is unsupported/,
  );
});

test("diff scope classifier separates production, test, docs and i18n other paths", () => {
  assert.equal(classifyDiffFilePath("loopx/control_plane/capabilities/a.ts"), "production");
  assert.equal(classifyDiffFilePath("apps/workbench/src/StewardOverview.tsx"), "production");
  assert.equal(classifyDiffFilePath("tests/test_lark_reply.py"), "test");
  assert.equal(classifyDiffFilePath("apps/workbench/test/unit.ts"), "test");
  assert.equal(classifyDiffFilePath("packages/x/src/foo.test.ts"), "test");
  assert.equal(classifyDiffFilePath("packages/x/src/foo.spec.tsx"), "test");
  assert.equal(classifyDiffFilePath("conftest.py"), "test");
  assert.equal(classifyDiffFilePath("docs/development/README.md"), "docs");
  assert.equal(classifyDiffFilePath("loopx/extensions/lark/README.md"), "docs");
  assert.equal(classifyDiffFilePath("STATUS.md"), "docs");
  assert.equal(classifyDiffFilePath("apps/workbench/packages/web/src/i18n/en.ts"), "other");
  assert.equal(classifyDiffFilePath("locales/fr/messages.json"), "other");
  assert.equal(classifyDiffFilePath("po/zh.po"), "other");
  // Test classification wins over Markdown documentation naming.
  assert.equal(classifyDiffFilePath("tests/fixtures/README.md"), "test");
});

test("diff scope breakdown aggregates class buckets", () => {
  const files = parseDiffFileEntries([
    { path: "loopx/extensions/lark/a.py", additions: 10, deletions: 2 },
    { path: "docs/guide.md", additions: 4, deletions: 0 },
    { path: "tests/test_a.py", additions: 7, deletions: 1 },
    { path: "loopx/extensions/lark/i18n/en.json", additions: 3, deletions: 0 },
  ]);
  assert.deepEqual(classifyDiffScope(files), {
    whole_pr: { files: 4, additions: 24, deletions: 3, net: 21 },
    production_only: { files: 1, additions: 10, deletions: 2, net: 8 },
    test_only: { files: 1, additions: 7, deletions: 1, net: 6 },
    docs_only: { files: 1, additions: 4, deletions: 0, net: 4 },
    other_only: { files: 1, additions: 3, deletions: 0, net: 3 },
  });
});

test("owner boundary signals flag a dual-stack candidate only when canonical owner is untouched and helpers survive", () => {
  const candidate = evaluateOwnerBoundarySignals({
    boundaries,
    files: [
      file("apps/workbench/packages/daemon/src/lark/event-bus.ts", {
        status: "added",
        additions: 400,
      }),
      file("apps/workbench/packages/daemon/src/feishu-chat.ts", {
        additions: 20,
        deletions: 4,
      }),
    ],
  });
  assert.equal(candidate.length, 1);
  const signal = candidate[0]!;
  assert.equal(signal.domain_id, "lark-runtime");
  assert.equal(signal.canonical_owner_touched, false);
  assert.deepEqual(signal.new_parallel_paths, [
    "apps/workbench/packages/daemon/src/lark/event-bus.ts",
  ]);
  assert.deepEqual(signal.legacy_helpers_deleted, []);
  assert.equal(signal.duplicate_stack_candidate, true);
  assert.equal(signal.boundary_violation_candidate, true);

  const canonicalTouched = evaluateOwnerBoundarySignals({
    boundaries,
    files: [
      file("apps/workbench/packages/daemon/src/lark/event-bus.ts", {
        status: "added",
        additions: 400,
      }),
      file("packages/loopx-lark/src/index.ts", { additions: 10, deletions: 2 }),
    ],
  });
  assert.equal(canonicalTouched[0]?.canonical_owner_touched, true);
  assert.deepEqual(canonicalTouched[0]?.touched_canonical_paths, [
    "packages/loopx-lark/src/index.ts",
  ]);
  assert.equal(canonicalTouched[0]?.duplicate_stack_candidate, false);

  const helperDeleted = evaluateOwnerBoundarySignals({
    boundaries,
    files: [
      file("apps/workbench/packages/daemon/src/lark/event-bus.ts", {
        status: "added",
        additions: 400,
      }),
      file("loopx/extensions/lark/presentation/legacy_card.py", {
        additions: 2,
        deletions: 8,
        deleted_lines: ["def _legacy_render_card(payload):"],
      }),
    ],
  });
  assert.equal(helperDeleted[0]?.canonical_owner_touched, true);
  assert.deepEqual(helperDeleted[0]?.legacy_helpers_deleted, [
    "_legacy_render_card",
  ]);
  assert.equal(helperDeleted[0]?.duplicate_stack_candidate, false);
});

test("owner boundary signals treat renames and helper deletions carefully", () => {
  const renamedIntoParallel = evaluateOwnerBoundarySignals({
    boundaries,
    files: [
      file("apps/workbench/packages/daemon/src/lark/event-bus.ts", {
        status: "renamed",
        previous_path: "loopx/legacy/event-bus.ts",
        additions: 2,
        deletions: 1,
      }),
    ],
  });
  assert.deepEqual(renamedIntoParallel[0]?.new_parallel_paths, [
    "apps/workbench/packages/daemon/src/lark/event-bus.ts",
  ]);
  assert.equal(renamedIntoParallel[0]?.duplicate_stack_candidate, true);

  const renamedWithinParallel = evaluateOwnerBoundarySignals({
    boundaries,
    files: [
      file("apps/workbench/packages/daemon/src/lark/event-bus-v2.ts", {
        status: "renamed",
        previous_path: "apps/workbench/packages/daemon/src/lark/event-bus.ts",
        additions: 2,
        deletions: 1,
      }),
    ],
  });
  assert.deepEqual(renamedWithinParallel[0]?.new_parallel_paths, []);
  assert.equal(renamedWithinParallel[0]?.duplicate_stack_candidate, false);

  // Added file under a canonical-owner path is canonical, not a parallel copy.
  const canonicalAdded = evaluateOwnerBoundarySignals({
    boundaries,
    files: [
      file("packages/loopx-lark/src/new-owner.ts", {
        status: "added",
        additions: 50,
      }),
    ],
  });
  assert.equal(canonicalAdded[0]?.canonical_owner_touched, true);
  assert.deepEqual(canonicalAdded[0]?.new_parallel_paths, []);

  const absentBoundaries = evaluateOwnerBoundarySignals({
    boundaries: null,
    files: [
      file("apps/workbench/packages/daemon/src/lark/event-bus.ts", {
        status: "added",
        additions: 50,
      }),
    ],
  });
  assert.deepEqual(absentBoundaries, []);
});

test("anti-gaming red line allows replacement-aware assert rewrites and test renames when test net delta is non-negative", () => {
  const rewrite = assessAntiGamingRedLine({
    boundaries,
    files: [
      file("loopx/extensions/lark/inbox_reply.py", {
        additions: 35,
        deletions: 2,
        deleted_lines: ["def _old_private_root_readback(route, message):"],
      }),
      file("tests/control_plane_ts/loopx_lark_package.test.ts", {
        additions: 32,
        deletions: 1,
        deleted_lines: [
          "    assert old_value == expected",
          ...Array.from({ length: 10 }, (_, index) =>
            `    assert result_${index + 1} == expected_${index + 1}`
          ),
        ],
        added_lines: [
          "    expect(newValue).toBe(expected)",
          "it('handles live reply target', () => {",
        ],
      }),
    ],
  });
  assert.equal(rewrite.anti_gaming_passed, true);
  assert.equal(rewrite.test_net_delta, 31);
  assert.equal(rewrite.removed_assert_lines, 11);
  assert.equal(rewrite.replacement_aware, true);
  assert.deepEqual(rewrite.deleted_test_files, []);
  assert.deepEqual(rewrite.advisory_reasons, []);

  const renamedTests = assessAntiGamingRedLine({
    boundaries,
    files: [
      file("tests/test_lark_inbox_reactions.py", {
        additions: 37,
        deletions: 5,
        deleted_lines: [
          "def test_generic_default_cleans_only_recorded_reaction():",
          "    assert policy == 'retain'",
        ],
        added_lines: [
          "def test_generic_default_retains_received_reaction():",
          "    assert policy == 'retain'",
        ],
      }),
    ],
  });
  assert.equal(renamedTests.anti_gaming_passed, true);
  assert.equal(renamedTests.test_net_delta, 32);
  assert.deepEqual(renamedTests.removed_test_definition_names, [
    "test_generic_default_cleans_only_recorded_reaction",
  ]);
  assert.deepEqual(renamedTests.added_test_definition_names, [
    "test_generic_default_retains_received_reaction",
  ]);
  assert.equal(renamedTests.removed_assert_lines, 1);
});

test("anti-gaming red line flags negative test delta, deleted tests, never-cut and security guard removals", () => {
  const negativeDelta = assessAntiGamingRedLine({
    boundaries,
    files: [
      file("tests/test_a.py", { additions: 2, deletions: 5 }),
    ],
  });
  assert.equal(negativeDelta.anti_gaming_passed, false);
  assert.equal(negativeDelta.test_net_delta, -3);
  assert.deepEqual(negativeDelta.advisory_reasons, ["test_net_delta_negative"]);

  const deletedTest = assessAntiGamingRedLine({
    boundaries,
    files: [
      file("tests/test_removed.py", {
        status: "deleted",
        additions: 0,
        deletions: 10,
      }),
      file("tests/test_added.py", { additions: 150, deletions: 0 }),
    ],
  });
  assert.equal(deletedTest.anti_gaming_passed, false);
  assert.equal(deletedTest.test_net_delta, 140);
  assert.deepEqual(deletedTest.deleted_test_files, ["tests/test_removed.py"]);
  assert.deepEqual(deletedTest.advisory_reasons, ["deleted_test_files"]);

  const renamedTestAway = assessAntiGamingRedLine({
    boundaries,
    files: [
      file("loopx/extensions/lark/provider_helpers.py", {
        status: "renamed",
        previous_path: "tests/test_helper.py",
        additions: 3,
        deletions: 1,
      }),
    ],
  });
  assert.equal(renamedTestAway.anti_gaming_passed, false);
  assert.deepEqual(renamedTestAway.deleted_test_files, [
    "tests/test_helper.py",
  ]);
  assert.deepEqual(renamedTestAway.advisory_reasons, ["deleted_test_files"]);

  const neverCut = assessAntiGamingRedLine({
    boundaries,
    files: [
      file("loopx/control_plane/quota/budget.py", {
        status: "deleted",
        additions: 0,
        deletions: 40,
      }),
      // Large LOC reduction elsewhere never offsets the red line.
      file("loopx/extensions/lark/verbose.py", {
        additions: 1,
        deletions: 800,
      }),
    ],
  });
  assert.equal(neverCut.anti_gaming_passed, false);
  assert.deepEqual(neverCut.never_cut_deletions, [
    "deleted:loopx/control_plane/quota/budget.py",
  ]);
  assert.deepEqual(neverCut.advisory_reasons, ["never_cut_deletions"]);

  const securityGuardRemoved = assessAntiGamingRedLine({
    boundaries,
    files: [
      file("loopx/control_plane/capabilities/public_boundary.py", {
        additions: 1,
        deletions: 4,
        deleted_lines: [
          "    assert_permitted(actor, 'quota')",
          "    require_permission(actor, 'public_safe')",
          "    raise PermissionError('denied')",
        ],
        added_lines: ["    return {'ok': True}"],
      }),
    ],
  });
  assert.equal(securityGuardRemoved.anti_gaming_passed, false);
  assert.equal(securityGuardRemoved.security_surface_advisories.length, 1);
  assert.match(
    securityGuardRemoved.security_surface_advisories[0] ?? "",
    /removed_guard_lines/,
  );
  assert.deepEqual(securityGuardRemoved.advisory_reasons, [
    "security_surface_advisories",
  ]);

  const benignProdDeletion = assessAntiGamingRedLine({
    boundaries,
    files: [
      file("loopx/extensions/lark/verbose.py", {
        additions: 1,
        deletions: 500,
      }),
    ],
  });
  assert.equal(benignProdDeletion.anti_gaming_passed, true);
});

test("diff paths canonicalize leading ./, duplicate slashes and backslashes consistently", () => {
  const parsed = parseDiffFileEntries([
    { path: "./tests//fixtures\\test_a.py", additions: 1, deletions: 0 },
    {
      path: ".\\src//legacy\\old.py",
      status: "renamed",
      previous_path: ".\\tests//old_test.py",
      additions: 2,
      deletions: 1,
    },
  ]);
  assert.equal(parsed[0]?.path, "tests/fixtures/test_a.py");
  assert.equal(parsed[1]?.path, "src/legacy/old.py");
  assert.equal(parsed[1]?.previous_path, "tests/old_test.py");
  assert.equal(classifyDiffFilePath("./tests//test_a.py"), "test");
  assert.equal(classifyDiffFilePath(".\\docs//README.md"), "docs");
  assert.equal(classifyDiffFilePath("./apps//workbench/src/App.tsx"), "production");

  const signals = evaluateOwnerBoundarySignals({
    boundaries,
    files: [
      file("./apps//workbench\\packages\\daemon\\src\\lark//event-bus.ts", {
        status: "added",
        additions: 40,
      }),
    ],
  });
  assert.deepEqual(signals[0]?.new_parallel_paths, [
    "apps/workbench/packages/daemon/src/lark/event-bus.ts",
  ]);
  assert.equal(signals[0]?.duplicate_stack_candidate, true);
  assert.equal(signals[0]?.canonical_owner_touched, false);

  const canonical = evaluateOwnerBoundarySignals({
    boundaries,
    files: [
      file("./apps//workbench/packages/daemon/src/lark//event-bus.ts", {
        status: "added",
        additions: 40,
      }),
      file(".\\packages//loopx-lark\\src//index.ts", {
        additions: 1,
        deletions: 0,
      }),
    ],
  });
  assert.equal(canonical[0]?.canonical_owner_touched, true);
  assert.deepEqual(canonical[0]?.touched_canonical_paths, [
    "packages/loopx-lark/src/index.ts",
  ]);
  assert.equal(canonical[0]?.duplicate_stack_candidate, false);

  const neverCut = assessAntiGamingRedLine({
    boundaries,
    files: [
      file("./loopx//control_plane//quota\\budget.py", {
        status: "deleted",
        additions: 0,
        deletions: 20,
      }),
      file("./loopx//other/renamed.py", {
        status: "renamed",
        previous_path: ".\\loopx//control_plane\\capabilities//helper.py",
        additions: 3,
        deletions: 3,
      }),
    ],
  });
  assert.equal(neverCut.anti_gaming_passed, false);
  assert.deepEqual(neverCut.never_cut_deletions, [
    "deleted:loopx/control_plane/quota/budget.py",
    "renamed_away:loopx/control_plane/capabilities/helper.py->loopx/other/renamed.py",
  ]);
  assert.ok(neverCut.advisory_reasons.includes("never_cut_deletions"));
});

test("extended test file and directory conventions trigger deletion anti-gaming", () => {
  const testPaths = [
    "pkg/handler_test.go",
    "pkg/user_spec.rb",
    "src/main/java/com/acme/FooTest.java",
    "src/main/java/com/acme/FooTests.java",
    "src/main/kotlin/com/acme/FooTest.kt",
    "src/main/dotnet/FooTest.cs",
    "src/main/dotnet/FooTests.cs",
    "spec/requests/users.rb",
    "testdata/sample.json",
    "e2e/flow.ts",
  ];
  assert.equal(
    classifyDiffFilePath("src/main/java/com/acme/Contest.java"),
    "production",
  );
  for (const testPath of testPaths) {
    assert.equal(classifyDiffFilePath(testPath), "test", testPath);
    const assessment = assessAntiGamingRedLine({
      boundaries,
      files: [
        file(testPath, {
          status: "deleted",
          additions: 0,
          deletions: 2,
        }),
      ],
    });
    assert.equal(assessment.anti_gaming_passed, false, testPath);
    assert.deepEqual(assessment.deleted_test_files, [testPath], testPath);
    assert.ok(
      assessment.advisory_reasons.includes("deleted_test_files"),
      testPath,
    );
  }
});

test("stateful patch parsing preserves ++/-- hunk content for anti-gaming consumers", () => {
  const assessment = assessAntiGamingRedLine({
    boundaries,
    files: [
      file("./loopx//control_plane//capabilities//public_boundary.py", {
        additions: 1,
        deletions: 1,
        patch_lines: [
          "diff --git a/loopx/control_plane/capabilities/public_boundary.py b/loopx/control_plane/capabilities/public_boundary.py",
          "--- a/loopx/control_plane/capabilities/public_boundary.py",
          "+++ b/loopx/control_plane/capabilities/public_boundary.py",
          "@@ -1 +1 @@",
          '---PermissionError("removed")',
          "+++return True",
        ],
      }),
    ],
  });
  assert.equal(assessment.anti_gaming_passed, false);
  assert.equal(assessment.security_surface_advisories.length, 1);
  assert.match(
    assessment.security_surface_advisories[0] ?? "",
    /removed_guard_lines:loopx\/control_plane\/capabilities\/public_boundary\.py:1>0/,
  );
});
