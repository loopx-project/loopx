import type { Api } from '../api';
import { applyGoal, type ApplyInput } from './launch';
import type { LoopSuggestedSchedule } from './discovery';
import { t } from '../i18n';

/** Creating a schedule cannot undo the Goal that already exists. */
export async function createConfirmedGoal(input: {
  api: Pick<Api, 'thread' | 'createSchedule' | 'updateSchedule'>;
  token: string | undefined;
  apply: ApplyInput;
  title: string;
  schedule: LoopSuggestedSchedule | null;
}) {
  const done = await applyGoal(input.token, input.apply);
  let scheduleError: string | undefined;
  if (input.schedule) {
    try {
      const thread = await input.api.thread(done.threadId);
      const schedule = await input.api.createSchedule({
        name: input.title, agent: thread.agent, cwd: thread.cwd,
        prompt: input.schedule.prompt, cron: input.schedule.cron, mode: 'same', threadId: done.threadId,
        permissionMode: thread.permissionMode, enabled: false,
        maxRuns: input.schedule.maxRuns ?? null, endAt: input.schedule.endAt ?? null,
      });
      // Older daemons ignore limits. Never enable an unbounded substitute for a bounded request.
      if (schedule.enabled || schedule.threadId !== done.threadId || schedule.mode !== 'same'
        || schedule.permissionMode !== thread.permissionMode
        || (schedule.maxRuns ?? null) !== (input.schedule.maxRuns ?? null)
        || (schedule.endAt ?? null) !== (input.schedule.endAt ?? null)) {
        throw new Error(t('loopx.goal.scheduleUnsupported'));
      }
      const enabled = await input.api.updateSchedule(schedule.id, { enabled: true });
      if (!enabled.enabled) throw new Error(t('loopx.goal.scheduleNotEnabled'));
    } catch (error) { scheduleError = error instanceof Error ? error.message : String(error); }
  }
  return { ...done, scheduleError };
}
