import { t } from '../i18n';
import type { LoopDiscoveryCandidate, LoopSuggestedSchedule } from './discovery';
import type { GoalPermission } from './launch';

export interface GoalPrefill {
  text: string;
  initialTitle?: string;
  initialCompletion?: string;
  initialBoundary?: string;
  initialPermission?: GoalPermission;
  initialCwd?: string;
  suggestedSchedule?: LoopSuggestedSchedule | null;
}

export function starterTemplates() {
  return [
    { id: 'feedback', title: t('loopStarter.feedback.title'), summary: t('loopStarter.feedback.summary'),
      objective: t('loopStarter.feedback.objective'), completion: t('loopStarter.feedback.completion'), boundary: t('loopStarter.feedback.boundary'),
      suggestedPermission: 'read_only', schedule: { label: t('loopStarter.feedback.schedule'), cron: '0 10 * * 1-5', prompt: t('loopStarter.feedback.prompt'), maxRuns: null } },
    { id: 'ui', title: t('loopStarter.ui.title'), summary: t('loopStarter.ui.summary'),
      objective: t('loopStarter.ui.objective'), completion: t('loopStarter.ui.completion'), boundary: t('loopStarter.ui.boundary'),
      suggestedPermission: 'workspace_auto', schedule: { label: t('loopStarter.ui.schedule'), cron: '0 15 * * 2,5', prompt: t('loopStarter.ui.prompt'), maxRuns: null } },
    { id: 'launch', title: t('loopStarter.launch.title'), summary: t('loopStarter.launch.summary'),
      objective: t('loopStarter.launch.objective'), completion: t('loopStarter.launch.completion'), boundary: t('loopStarter.launch.boundary'),
      suggestedPermission: 'read_only', schedule: { label: t('loopStarter.launch.schedule'), cron: '0 10 * * *', prompt: t('loopStarter.launch.prompt'), maxRuns: 7 } },
  ] satisfies Array<Pick<LoopDiscoveryCandidate, 'title' | 'summary' | 'objective' | 'completion' | 'boundary' | 'suggestedPermission' | 'schedule'> & { id: 'feedback' | 'ui' | 'launch' }>;
}

export function goalPrefill(candidate: Pick<LoopDiscoveryCandidate, 'title' | 'objective' | 'completion' | 'boundary' | 'suggestedPermission' | 'schedule' | 'cwd'>, cwd: string): GoalPrefill {
  return { text: candidate.objective, initialTitle: candidate.title, initialCompletion: candidate.completion,
    initialBoundary: candidate.boundary, initialPermission: candidate.suggestedPermission,
    initialCwd: candidate.cwd ?? cwd, suggestedSchedule: candidate.schedule };
}
