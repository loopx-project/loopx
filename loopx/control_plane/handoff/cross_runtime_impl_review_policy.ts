/** Single TypeScript owner for cross-runtime impl/review demo packet construction and Markdown rendering. */
import {
  compactPythonWhitespace,
  isPythonWhitespaceCode,
} from "../coordination/python_whitespace.ts";
import type {JsonObject} from "../effect_program.ts";
import {EffectRuntimeRequestError} from "../effect_runtime_errors.ts";

export const CROSS_RUNTIME_IMPL_REVIEW_REQUEST_SCHEMA =
  "handoff_cross_runtime_impl_review_request_v0";
export const CROSS_RUNTIME_IMPL_REVIEW_RESULT_SCHEMA =
  "handoff_cross_runtime_impl_review_result_v0";

const CROSS_RUNTIME_IMPL_REVIEW_OUTPUT_SCHEMA =
  "cross_runtime_impl_review_demo_packet_v0";

const PRIVATE_PATTERNS: readonly RegExp[] = [
  /\/Users\/[A-Za-z0-9._-]+\//,
  /\/home\/[A-Za-z0-9._-]+\//,
  /\/private\//,
  /[A-Za-z]:\\\\Users\\\\/,
  /\bBearer\s+[A-Za-z0-9._-]+/,
  /\bAKIA[0-9A-Z]{16}\b/,
  /\b(?:OPENAI|ANTHROPIC|AWS|GITHUB)_[A-Z0-9_]*KEY\b/,
];

function isRecord(value: unknown): value is JsonObject {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function isPythonTruthy(value: unknown): boolean {
  if (
    value === null ||
    value === undefined ||
    value === false ||
    value === 0 ||
    value === ""
  ) {
    return false;
  }
  if (Array.isArray(value)) return value.length > 0;
  if (typeof value === "object") {
    return Object.keys(value as Record<string, unknown>).length > 0;
  }
  return true;
}

function pyStrOrEmpty(value: unknown): string {
  if (!isPythonTruthy(value)) return "";
  if (typeof value === "string") return value;
  if (typeof value === "boolean") return value ? "True" : "False";
  return String(value);
}

function pyFormatScalar(value: unknown): string {
  if (value === null || value === undefined) return "None";
  if (typeof value === "boolean") return value ? "True" : "False";
  if (typeof value === "string") return value;
  return String(value);
}

function rstripPythonWhitespace(value: string): string {
  let end = value.length;
  while (end > 0 && isPythonWhitespaceCode(value.charCodeAt(end - 1))) {
    end -= 1;
  }
  return end === value.length ? value : value.slice(0, end);
}

/** Match Python `repr(str)` for public-safe single-line strings. */
export function pyStringRepr(text: string): string {
  const hasSingle = text.includes("'");
  const hasDouble = text.includes('"');
  const quote = hasSingle && !hasDouble ? '"' : "'";
  let escaped = "";
  for (const ch of text) {
    const code = ch.codePointAt(0) ?? 0;
    if (ch === "\\") {
      escaped += "\\\\";
    } else if (ch === quote) {
      escaped += `\\${quote}`;
    } else if (ch === "\n") {
      escaped += "\\n";
    } else if (ch === "\r") {
      escaped += "\\r";
    } else if (ch === "\t") {
      escaped += "\\t";
    } else if (code < 0x20 || code === 0x7f) {
      escaped += `\\x${code.toString(16).padStart(2, "0")}`;
    } else {
      escaped += ch;
    }
  }
  return `${quote}${escaped}${quote}`;
}

function compactText(value: unknown): string {
  return compactPythonWhitespace(pyStrOrEmpty(value));
}

function checkPublicSafeText(
  value: unknown,
  field: string,
): {ok: true} | {ok: false; error: string} {
  const text = compactText(value);
  if (!text) {
    return {ok: false, error: `${field} must not be empty`};
  }
  for (const pattern of PRIVATE_PATTERNS) {
    if (pattern.test(text)) {
      return {ok: false, error: `${field} contains private-looking material`};
    }
  }
  return {ok: true};
}

export interface CrossRuntimeDemoInput {
  preset: string;
  dry_run: unknown;
  goal_id: string;
  requirement: string;
  implementer_agent_id: string;
  reviewer_agent_id: string;
  verifier: string;
  generated_at: string;
}

export function buildCrossRuntimeImplReviewDemoPacket(
  input: CrossRuntimeDemoInput,
): JsonObject {
  const dryRunTruthy = isPythonTruthy(input.dry_run);
  if (input.preset !== "claude-codex") {
    return {
      ok: false,
      schema_version: CROSS_RUNTIME_IMPL_REVIEW_OUTPUT_SCHEMA,
      preset: input.preset,
      dry_run: (input.dry_run ?? null) as JsonObject[string],
      error: "unsupported preset; supported presets: claude-codex",
    };
  }
  if (!dryRunTruthy) {
    return {
      ok: false,
      schema_version: CROSS_RUNTIME_IMPL_REVIEW_OUTPUT_SCHEMA,
      preset: input.preset,
      dry_run: false,
      error: "impl-review demo is dry-run only; pass --dry-run",
    };
  }

  const fields: ReadonlyArray<readonly [string, string]> = [
    ["goal_id", input.goal_id],
    ["requirement", input.requirement],
    ["implementer_agent_id", input.implementer_agent_id],
    ["reviewer_agent_id", input.reviewer_agent_id],
    ["verifier", input.verifier],
  ];
  for (const [field, value] of fields) {
    const check = checkPublicSafeText(value, field);
    if (!check.ok) {
      return {
        ok: false,
        schema_version: CROSS_RUNTIME_IMPL_REVIEW_OUTPUT_SCHEMA,
        preset: input.preset,
        dry_run: (input.dry_run ?? null) as JsonObject[string],
        error: check.error,
      };
    }
  }

  const requirement = compactText(input.requirement);
  const verifier = compactText(input.verifier);
  const implementationTodo = `[P0] Implement bounded requirement: ${requirement}`;
  const reviewTodo =
    "[P0] Review implementation evidence: " +
    "produce PASS/BLOCK/INCONCLUSIVE verdict with verifier and handoff.";

  const plannedTodos = [
    {
      todo_key: "implementation",
      role: "agent",
      priority: "P0",
      claimed_by: input.implementer_agent_id,
      runtime: "claude_code",
      action_kind: "cross_runtime_implementation",
      text: implementationTodo,
      would_write: false,
      owned_outputs: [
        "patch summary",
        "changed files summary",
        "first verifier attempt",
        "implementation evidence summary",
      ],
      must_not: [
        "approve its own review gate",
        "publish, merge, or comment externally without owner approval",
        "include raw Claude Code transcript",
      ],
    },
    {
      todo_key: "review",
      role: "agent",
      priority: "P0",
      claimed_by: input.reviewer_agent_id,
      runtime: "codex",
      action_kind: "cross_runtime_review",
      text: reviewTodo,
      would_write: false,
      owned_outputs: [
        "review verdict",
        "blocker list",
        "verifier recommendation",
        "next handoff",
      ],
      must_not: [
        "rewrite the implementation without a fix todo",
        "treat style preferences as blockers",
        "include raw Codex transcript",
      ],
    },
  ];

  const commands = [
    {
      step: "add_implementation_todo",
      command:
        `loopx todo add --goal-id ${input.goal_id} --role agent ` +
        `--text ${pyStringRepr(implementationTodo)} --claimed-by ${input.implementer_agent_id}`,
      would_write: true,
      execution_allowed_in_packet: false,
    },
    {
      step: "add_review_todo",
      command:
        `loopx todo add --goal-id ${input.goal_id} --role agent ` +
        `--text ${pyStringRepr(reviewTodo)} --claimed-by ${input.reviewer_agent_id}`,
      would_write: true,
      execution_allowed_in_packet: false,
    },
    {
      step: "check_implementation_quota",
      command:
        `loopx --format json quota should-run --goal-id ${input.goal_id} ` +
        `--agent-id ${input.implementer_agent_id} --runtime-profile generic_cli`,
      would_write: false,
      execution_allowed_in_packet: false,
    },
    {
      step: "claim_implementation_todo",
      command:
        `loopx todo claim --goal-id ${input.goal_id} --todo-id <implementation_todo_id> ` +
        `--claimed-by ${input.implementer_agent_id} --agent-id ${input.implementer_agent_id}`,
      would_write: true,
      execution_allowed_in_packet: false,
    },
    {
      step: "handoff_review_packet",
      command: `loopx review-packet --goal-id ${input.goal_id}`,
      would_write: false,
      execution_allowed_in_packet: false,
    },
    {
      step: "check_review_quota",
      command:
        `loopx --format json quota should-run --goal-id ${input.goal_id} ` +
        `--agent-id ${input.reviewer_agent_id} --runtime-profile generic_cli`,
      would_write: false,
      execution_allowed_in_packet: false,
    },
  ];

  return {
    ok: true,
    schema_version: CROSS_RUNTIME_IMPL_REVIEW_OUTPUT_SCHEMA,
    preset: input.preset,
    generated_at: input.generated_at,
    dry_run: true,
    writes_state: false,
    launches_runtime: false,
    external_reads_performed: false,
    external_writes_performed: false,
    raw_transcripts_captured: false,
    goal_id: input.goal_id,
    requirement,
    verifier,
    roles: {
      implementer: {
        agent_id: input.implementer_agent_id,
        runtime: "claude_code",
        visible_entry: ["/loopx <implementation goal>", "/loop"],
      },
      reviewer: {
        agent_id: input.reviewer_agent_id,
        runtime: "codex",
        visible_entry: ["/loopx Review <implementation evidence>"],
      },
    },
    planned_todos: plannedTodos,
    commands,
    review_verdict_contract: {
      verdict: "PASS | BLOCK | INCONCLUSIVE",
      blockers:
        "objective defects only: failing tests, broken behavior, unmet " +
        "requirement, unsafe boundary",
      suggestions: "non-blocking style, naming, or follow-up notes",
      verifier,
      handoff: "implementer fix | reviewer accept | user gate | archive",
    },
    evidence_boundary: {
      allowed: [
        "public-safe requirement summary",
        "todo ids and agent ids",
        "changed-file summary",
        "verifier command and pass/fail/inconclusive label",
        "review verdict and blocker titles",
        "review-packet or dashboard links",
      ],
      forbidden: [
        "raw Claude or Codex transcripts",
        "private prompts, credentials, local secrets, or private document links",
        "raw benchmark task text, trajectories, logs, or verifier tails",
        "unpublished maintainer messages",
        "permission changes, merge, publish, or external comments without owner gate",
      ],
    },
    stop_conditions: [
      "user gate required",
      "source or write boundary unclear",
      "verifier missing or inconclusive",
      "reviewer BLOCK verdict with no bounded fix todo",
    ],
  };
}

export function renderCrossRuntimeImplReviewDemoMarkdown(
  payload: JsonObject,
): string {
  const lines = [
    "# Cross-Runtime Impl/Review Demo Packet",
    "",
    `- ok: \`${pyFormatScalar(payload.ok)}\``,
    `- schema_version: \`${pyFormatScalar(payload.schema_version)}\``,
    `- preset: \`${pyFormatScalar(payload.preset)}\``,
    `- dry_run: \`${pyFormatScalar(payload.dry_run)}\``,
    `- writes_state: \`${pyFormatScalar(payload.writes_state)}\``,
    `- launches_runtime: \`${pyFormatScalar(payload.launches_runtime)}\``,
  ];
  if (!isPythonTruthy(payload.ok)) {
    lines.push(`- error: ${pyFormatScalar(payload.error)}`);
    return `${rstripPythonWhitespace(lines.join("\n"))}\n`;
  }

  lines.push(
    `- goal_id: \`${pyFormatScalar(payload.goal_id)}\``,
    `- verifier: \`${pyFormatScalar(payload.verifier)}\``,
    "",
    "## Planned Todos",
  );
  if (Array.isArray(payload.planned_todos)) {
    for (const todo of payload.planned_todos) {
      if (isRecord(todo)) {
        lines.push(
          `- \`${pyFormatScalar(todo.todo_key)}\` \`${pyFormatScalar(todo.claimed_by)}\` ` +
            `${pyFormatScalar(todo.text)}`,
        );
      }
    }
  }
  lines.push("", "## Commands");
  if (Array.isArray(payload.commands)) {
    for (const command of payload.commands) {
      if (isRecord(command)) {
        lines.push(`- \`${pyFormatScalar(command.command)}\``);
      }
    }
  }
  lines.push("", "## Review Verdict");
  if (isRecord(payload.review_verdict_contract)) {
    for (const [key, value] of Object.entries(
      payload.review_verdict_contract,
    )) {
      lines.push(`- \`${key}\`: ${pyFormatScalar(value)}`);
    }
  }
  lines.push("", "## Boundary");
  if (isRecord(payload.evidence_boundary)) {
    const allowed = Array.isArray(payload.evidence_boundary.allowed)
      ? payload.evidence_boundary.allowed.map(pyFormatScalar).join("; ")
      : "";
    const forbidden = Array.isArray(payload.evidence_boundary.forbidden)
      ? payload.evidence_boundary.forbidden.map(pyFormatScalar).join("; ")
      : "";
    lines.push(`- allowed: ${allowed}`);
    lines.push(`- forbidden: ${forbidden}`);
  }
  return `${rstripPythonWhitespace(lines.join("\n"))}\n`;
}

function requireString(value: unknown, label: string): string {
  if (typeof value !== "string") {
    throw new EffectRuntimeRequestError(`${label} must be a string`);
  }
  return value;
}

export function evaluateCrossRuntimeImplReviewPolicy(
  params: JsonObject,
): JsonObject {
  if (
    !isRecord(params) ||
    params.schema_version !== CROSS_RUNTIME_IMPL_REVIEW_REQUEST_SCHEMA
  ) {
    throw new EffectRuntimeRequestError(
      `handoff.cross_runtime_impl_review.project requires schema_version=${CROSS_RUNTIME_IMPL_REVIEW_REQUEST_SCHEMA}`,
    );
  }
  const operation = params.operation;
  if (operation === "build_packet") {
    if (typeof params.dry_run !== "boolean") {
      throw new EffectRuntimeRequestError("dry_run must be a boolean");
    }
    return {
      schema_version: CROSS_RUNTIME_IMPL_REVIEW_RESULT_SCHEMA,
      packet: buildCrossRuntimeImplReviewDemoPacket({
        preset: requireString(params.preset, "preset"),
        dry_run: params.dry_run,
        goal_id: requireString(params.goal_id, "goal_id"),
        requirement: requireString(params.requirement, "requirement"),
        implementer_agent_id: requireString(
          params.implementer_agent_id,
          "implementer_agent_id",
        ),
        reviewer_agent_id: requireString(
          params.reviewer_agent_id,
          "reviewer_agent_id",
        ),
        verifier: requireString(params.verifier, "verifier"),
        generated_at: requireString(params.generated_at, "generated_at"),
      }),
    };
  }
  if (operation === "render_markdown") {
    if (!isRecord(params.payload)) {
      throw new EffectRuntimeRequestError("payload must be an object");
    }
    return {
      schema_version: CROSS_RUNTIME_IMPL_REVIEW_RESULT_SCHEMA,
      markdown: renderCrossRuntimeImplReviewDemoMarkdown(params.payload),
    };
  }
  throw new EffectRuntimeRequestError(
    `handoff.cross_runtime_impl_review.project unsupported operation: ${String(operation)}`,
  );
}
