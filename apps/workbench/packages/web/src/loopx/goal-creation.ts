import { joinGoalConversation } from './join';
import { getLoopxHostId } from './host-url';
import type { Api, Schedule } from '../api';
import { applyGoal, applyManagedGoal, type GoalPreview, type ApplyInput } from './launch';
import type { LoopSuggestedSchedule } from './discovery';
import { t } from '../i18n';

/** The schedule as it was created, for the notice after a one-click creation. */
export type CreatedSchedule = Pick<Schedule, 'id' | 'cron' | 'maxRuns' | 'endAt'>;

/** Creating a schedule cannot undo the Goal that already exists: the Goal is kept and the schedule failure reported. */
export async function createConfirmedGoal(input: {
  api: Pick<Api, 'thread' | 'createSchedule' | 'updateSchedule'>;
  token: string | undefined;
  apply: ApplyInput;
  title: string;
  schedule: LoopSuggestedSchedule | null;
}): Promise<{ threadId: string; goalId: string; turnId?: string | null; reused?: boolean; delivery?: 'uncertain'; schedule?: CreatedSchedule; scheduleError?: string }> {
  const done = await applyGoal(input.token, input.apply);
  let scheduleError: string | undefined;
  let schedule: CreatedSchedule | undefined;
  if (input.schedule) {
    try {
      const thread = await input.api.thread(done.threadId);
      const created = await input.api.createSchedule({
        name: input.title, agent: thread.agent, cwd: thread.cwd,
        prompt: input.schedule.prompt, cron: input.schedule.cron, mode: 'same', threadId: done.threadId,
        permissionMode: thread.permissionMode, enabled: false,
        maxRuns: input.schedule.maxRuns ?? null, endAt: input.schedule.endAt ?? null,
      });
      // Older daemons ignore limits. Never enable an unbounded substitute for a bounded request.
      if (created.enabled || created.threadId !== done.threadId || created.mode !== 'same'
        || created.permissionMode !== thread.permissionMode
        || (created.maxRuns ?? null) !== (input.schedule.maxRuns ?? null)
        || (created.endAt ?? null) !== (input.schedule.endAt ?? null)) {
        throw new Error(t('loopx.goal.scheduleUnsupported'));
      }
      const enabled = await input.api.updateSchedule(created.id, { enabled: true });
      if (!enabled.enabled) throw new Error(t('loopx.goal.scheduleNotEnabled'));
      schedule = { id: enabled.id, cron: enabled.cron, maxRuns: enabled.maxRuns ?? null, endAt: enabled.endAt ?? null };
    } catch (error) { scheduleError = error instanceof Error ? error.message : String(error); }
  }
  return { ...done, schedule, scheduleError };
}

/** Core starts the only writer. Join without text so the Workbench conversation stays idle. */
export async function createManagedGoal(token: string | undefined, preview: GoalPreview) {
  if (!preview.managed || preview.permission !== 'workspace_auto') throw new Error(t('turns.unsupported'));
  const host = getLoopxHostId();
  const result = await applyManagedGoal(token, preview);
  if (!result.managed || result.goalId !== preview.goalId || result.managedAgentId !== preview.goalAgent) {
    throw new Error(t('turns.actionFailed'));
  }
  // Failure to bind the conversation cannot undo creation. Go to the existing Goal.
  if (host !== getLoopxHostId()) return null;
  const joined = await joinGoalConversation(token, { goalId: result.goalId, agent: preview.agent, cwd: preview.workspace }).catch(() => null);
  return joined?.goalId === result.goalId ? joined.threadId : null;
}
