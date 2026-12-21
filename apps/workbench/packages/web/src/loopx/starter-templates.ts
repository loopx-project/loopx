import { t } from '../i18n';
import type { LoopDiscoveryCandidate } from './discovery';
import type { GoalPermission } from './launch';

export interface GoalPrefill {
  text: string;
  initialTitle?: string;
  initialCompletion?: string;
  initialBoundary?: string;
  initialPermission?: GoalPermission;
  initialCwd?: string;
}

export function starterTemplates() {
  return [
    { id: 'feedback', title: t('loopStarter.feedback.title'), summary: t('loopStarter.feedback.summary'),
      objective: t('loopStarter.feedback.objective'), completion: t('loopStarter.feedback.completion'), boundary: t('loopStarter.feedback.boundary') },
    { id: 'ui', title: t('loopStarter.ui.title'), summary: t('loopStarter.ui.summary'),
      objective: t('loopStarter.ui.objective'), completion: t('loopStarter.ui.completion'), boundary: t('loopStarter.ui.boundary') },
    { id: 'launch', title: t('loopStarter.launch.title'), summary: t('loopStarter.launch.summary'),
      objective: t('loopStarter.launch.objective'), completion: t('loopStarter.launch.completion'), boundary: t('loopStarter.launch.boundary') },
  ] satisfies Array<Pick<LoopDiscoveryCandidate, 'title' | 'summary' | 'objective' | 'completion' | 'boundary' | 'suggestedPermission'> & { id: 'feedback' | 'ui' | 'launch' }>;
}

export function goalPrefill(candidate: Pick<LoopDiscoveryCandidate, 'title' | 'objective' | 'completion' | 'boundary' | 'suggestedPermission' | 'cwd'>, cwd: string): GoalPrefill {
  return { text: candidate.objective, initialTitle: candidate.title, initialCompletion: candidate.completion,
    initialBoundary: candidate.boundary, initialPermission: candidate.suggestedPermission,
    initialCwd: candidate.cwd ?? cwd };
}
