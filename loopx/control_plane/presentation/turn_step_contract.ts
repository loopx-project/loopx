/** Shared public Core activity DTO mirroring loopx/presentation/codex_activity.py. */
export const TURN_STEP_KINDS = ["reasoning", "command", "tool", "search", "file_change"] as const;
export const TURN_STEP_STATES = ["running", "completed", "failed"] as const;
export const TURN_COMMAND_VERBS = ["read", "search", "list", "run"] as const;

export interface TurnStep {
  id: string;
  kind: (typeof TURN_STEP_KINDS)[number];
  state: (typeof TURN_STEP_STATES)[number];
  title: string;
  verb?: (typeof TURN_COMMAND_VERBS)[number];
  detail?: string;
  reasoning_summary?: true;
  duration_ms?: number;
  exit_code?: number;
  count?: number;
}
