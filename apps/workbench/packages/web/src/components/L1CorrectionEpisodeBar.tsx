import { t } from '../i18n';
import {
  buildEpisodeInterventionDraft,
  type L1CorrectionEpisode,
} from '../loopx/correction-episodes';

function challengeLabel(episode: L1CorrectionEpisode): string {
  switch (episode.challenge.state) {
    case 'challenged': return t('loopx.correction.stage.challenged');
    case 'cancelled': return t('loopx.correction.stage.cancelled');
    case 'initial': return t('loopx.correction.stage.initialRequest');
    default: return t('common.unknown');
  }
}

function revisionLabel(episode: L1CorrectionEpisode): string {
  const rev = `v${episode.revision.currentRevision}`;
  switch (episode.revision.state) {
    case 'revised_returned': return t('loopx.correction.stage.revisedReturned', rev);
    case 'initial_returned': return t('loopx.correction.stage.initialReturned', rev);
    case 'stale_reply': return t('loopx.correction.stage.staleReply', rev);
    case 'cancelled': return t('loopx.correction.stage.cancelled');
    default: return t('loopx.correction.stage.awaitingRevision', rev);
  }
}

function verificationLabel(episode: L1CorrectionEpisode): string {
  switch (episode.verification.state) {
    case 'verified_current': return t('loopx.correction.stage.verifiedCurrent');
    case 'stale_version': return t('loopx.correction.stage.staleVersion');
    case 'unavailable': return t('loopx.correction.stage.verificationUnavailable');
    default: return t('loopx.correction.stage.unverified');
  }
}

function adoptionLabel(episode: L1CorrectionEpisode): string {
  switch (episode.adoption.state) {
    case 'adopted': return t('loopx.correction.stage.adopted');
    case 'rejected': return t('loopx.correction.stage.rejected');
    case 'blocked_stale': return t('loopx.correction.stage.blockedStale');
    case 'pending_decision': return t('loopx.correction.stage.pendingDecision');
    case 'cancelled': return t('loopx.correction.stage.cancelled');
    default: return t('loopx.correction.stage.adoptionUnknown');
  }
}

function stageTone(state: string): string {
  if (state === 'verified_current' || state === 'adopted' || state === 'revised_returned') return 'is-ok';
  if (state === 'stale_version' || state === 'stale_reply' || state === 'blocked_stale' || state === 'rejected') return 'is-danger';
  if (state === 'challenged' || state === 'pending_decision' || state === 'awaiting') return 'is-active';
  return 'is-muted';
}

export function L1CorrectionEpisodeBar({
  episode,
  onDiscuss,
}: {
  episode: L1CorrectionEpisode;
  onDiscuss?: (draft: string) => void;
}) {
  const steps = [
    { key: 'challenge', name: t('loopx.correction.step.challenge'), value: challengeLabel(episode), tone: stageTone(episode.challenge.state) },
    { key: 'revision', name: t('loopx.correction.step.revision'), value: revisionLabel(episode), tone: stageTone(episode.revision.state) },
    { key: 'verification', name: t('loopx.correction.step.verification'), value: verificationLabel(episode), tone: stageTone(episode.verification.state) },
    { key: 'adoption', name: t('loopx.correction.step.adoption'), value: adoptionLabel(episode), tone: stageTone(episode.adoption.state) },
  ];

  return (
    <div className="l1-episode" data-l1-episode={episode.requestId}>
      <ol className="l1-episode-chain" aria-label={t('loopx.correction.chainLabel')}>
        {steps.map(step => (
          <li key={step.key} className={`l1-episode-step ${step.tone}`} data-l1-stage={step.key}>
            <span className="l1-episode-step-name">{step.name}</span>
            <strong className="l1-episode-step-value">{step.value}</strong>
          </li>
        ))}
      </ol>
      {episode.adoption.blockedByStaleVersion && (
        <p className="goal-failure l1-episode-note" role="status" data-l1-stale-block="true">
          {t('loopx.correction.staleBlocksAdoption')}
        </p>
      )}
      {episode.interventions.canDiscussInPlace && onDiscuss && (
        <div className="l1-episode-actions">
          <button
            type="button"
            className="goal-task-btn"
            onClick={() => onDiscuss(buildEpisodeInterventionDraft(episode, 'challenge'))}
          >
            {t('loopx.correction.challengeAction')}
          </button>
          <button
            type="button"
            className="goal-task-btn"
            onClick={() => onDiscuss(buildEpisodeInterventionDraft(episode, 'verify_and_adopt'))}
          >
            {episode.adoption.blockedByStaleVersion
              ? t('loopx.correction.reverifyAction')
              : t('loopx.correction.adoptReviewAction')}
          </button>
        </div>
      )}
    </div>
  );
}
