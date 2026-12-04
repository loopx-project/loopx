import type { LoopxAttention } from '../loopx/status';
import type { LoopMatterState, LoopSupervisionOutcome } from '../loopx/supervision';
import { t } from '../i18n';
import { IconCheck, IconChevron, IconSettings, IconShield } from './icons';

export interface LoopSupervisionBarProps {
  goalId: string;
  state: LoopMatterState;
  attention: LoopxAttention | undefined;
  onOpenGeneralSettings: () => void;
  onOpenApprovals: () => void;
}

function summarizeReceipt(receipt: LoopSupervisionOutcome): string {
  if (receipt.mode === 'revoke') {
    if (receipt.revokedTaskIds.length === 0) return t('mainConv.supervise.receiptRevokedNone');
    return t('mainConv.supervise.receiptRevoked', receipt.revokedTaskIds.length);
  }
  if (receipt.stoppedForApproval) {
    return t('mainConv.supervise.receiptStoppedApproval', receipt.pendingApprovalsCount);
  }
  if (receipt.noEligibleTasks) {
    return t('mainConv.supervise.receiptNoTasks');
  }
  if (!receipt.globalEnabled) {
    return t(
      'mainConv.supervise.receiptGrantedGlobalOff',
      receipt.activeGrantCount,
      receipt.eligibleTaskCount,
      receipt.grantedTaskIds.length,
      receipt.alreadyGrantedTaskIds.length,
    );
  }
  return t(
    'mainConv.supervise.receiptActiveScoped',
    receipt.activeGrantCount,
    receipt.eligibleTaskCount,
    receipt.grantedTaskIds.length,
    receipt.alreadyGrantedTaskIds.length,
  );
}

export function LoopSupervisionBar({
  goalId,
  state,
  attention,
  onOpenGeneralSettings,
  onOpenApprovals,
}: LoopSupervisionBarProps) {
  const {
    globalSupervisionEnabled,
    approvalCards,
    activeGrantsByTaskId,
    hasAnyLoopGrant,
    eligibleTaskCount,
    loopRecentEvents,
    supervisionUi,
    setSupervisionPanelOpen,
    runSupervision,
  } = state;

  const activeGrantCount = activeGrantsByTaskId.size;
  const pendingCount = approvalCards.length;
  const isFullySupervised =
    globalSupervisionEnabled &&
    eligibleTaskCount > 0 &&
    activeGrantCount === eligibleTaskCount &&
    pendingCount === 0;

  const summaryTone = pendingCount > 0
    ? 'is-waiting'
    : isFullySupervised || (globalSupervisionEnabled && activeGrantCount > 0)
      ? 'is-active'
      : activeGrantCount > 0
        ? 'is-partial'
        : 'is-off';

  const summaryText = pendingCount > 0
    ? t('mainConv.supervise.statusWaiting', pendingCount)
    : globalSupervisionEnabled && activeGrantCount > 0
      ? t('mainConv.supervise.statusActive', activeGrantCount, eligibleTaskCount)
      : !globalSupervisionEnabled && activeGrantCount > 0
        ? t('mainConv.supervise.statusGrantedGlobalOff', activeGrantCount, eligibleTaskCount)
        : globalSupervisionEnabled
          ? t('mainConv.supervise.statusGlobalOnIdle')
          : t('mainConv.supervise.statusGlobalOff');

  return (
    <section
      className="loop-supervise-wrap"
      data-testid="loop-supervise-bar"
      data-goal-id={goalId}
      data-global-supervision={globalSupervisionEnabled ? 'on' : 'off'}
      data-supervision-active={isFullySupervised ? 'true' : 'false'}
      aria-label={t('mainConv.supervise.label')}
    >
      <div className="loop-supervise-bar">
        <button
          type="button"
          className="loop-supervise-summary"
          data-testid="loop-supervise-toggle"
          aria-expanded={supervisionUi.panelOpen}
          onClick={() => setSupervisionPanelOpen(!supervisionUi.panelOpen)}
        >
          <span className={`loop-supervise-dot ${summaryTone}`} aria-hidden="true" />
          <span className="loop-supervise-status-text">{summaryText}</span>
          <IconChevron size={13} open={supervisionUi.panelOpen} />
        </button>

        <div className="loop-supervise-actions">
          {!globalSupervisionEnabled && (
            <button
              type="button"
              className="loop-supervise-settings-link"
              data-testid="loop-supervise-open-settings"
              onClick={onOpenGeneralSettings}
            >
              <IconSettings size={13} />
              <span>{t('mainConv.supervise.openSettings')}</span>
            </button>
          )}
          {isFullySupervised ? (
            <button
              type="button"
              className="loop-supervise-btn is-active"
              data-testid="loop-supervise-active-btn"
              onClick={() => setSupervisionPanelOpen(!supervisionUi.panelOpen)}
            >
              <IconCheck size={13} />
              <span>{t('mainConv.supervise.activeCta')}</span>
            </button>
          ) : (
            <button
              type="button"
              className="loop-supervise-btn"
              data-testid="loop-supervise-btn"
              disabled={supervisionUi.busy}
              onClick={() => void runSupervision('supervise', 'top_bar')}
            >
              <IconShield size={13} />
              <span>{supervisionUi.busy ? t('mainConv.supervise.running') : t('mainConv.supervise.cta')}</span>
            </button>
          )}
        </div>
      </div>

      {supervisionUi.panelOpen && (
        <div className="loop-supervise-panel" data-testid="loop-supervise-panel">
          <div className="loop-supervise-panel-row">
            <span className="loop-supervise-kv-label">{t('mainConv.supervise.globalSwitchLabel')}</span>
            <span className={`loop-supervise-switch-pill ${globalSupervisionEnabled ? 'is-on' : 'is-off'}`}>
              {globalSupervisionEnabled ? t('general.supervisionEnabledOn') : t('general.supervisionEnabledOff')}
            </span>
            {!globalSupervisionEnabled && (
              <button
                type="button"
                className="main-dock-link-btn"
                data-testid="loop-supervise-panel-settings"
                onClick={onOpenGeneralSettings}
              >
                {t('mainConv.supervise.goGeneralSettings')}
              </button>
            )}
          </div>

          {!globalSupervisionEnabled && (
            <p className="loop-supervise-note" data-testid="loop-supervise-global-off-note">
              {t('mainConv.supervise.globalOffHint')}
            </p>
          )}

          <div className="loop-supervise-panel-row">
            <span className="loop-supervise-kv-label">{t('mainConv.supervise.scopeLabel')}</span>
            <span className="loop-supervise-kv-value" data-testid="loop-supervise-scope-summary" title={goalId}>
              {t('mainConv.supervise.scopeSummary', activeGrantCount, eligibleTaskCount)}
            </span>
            <code className="loop-supervise-goal-id">{goalId}</code>
          </div>

          <p className="loop-supervise-boundary">{t('mainConv.supervise.boundaryHint')}</p>

          {attention?.recommendedAction && (
            <p className="loop-supervise-rec">
              <strong>{t('mainConv.supervise.recommendationLabel')}</strong>
              <span>{attention.recommendedAction}</span>
            </p>
          )}

          {supervisionUi.error && (
            <p className="main-dock-error" role="alert" data-testid="loop-supervise-error">
              {supervisionUi.error}
            </p>
          )}

          {supervisionUi.receipt && (
            <div
              className={`loop-supervise-receipt${supervisionUi.receipt.stoppedForApproval ? ' is-waiting' : !supervisionUi.receipt.globalEnabled ? ' is-warn' : ''}`}
              role="status"
              data-testid="loop-supervise-receipt"
              data-source={supervisionUi.receipt.source}
              data-mode={supervisionUi.receipt.mode}
            >
              <span className="loop-supervise-receipt-source">
                {supervisionUi.receipt.source === 'chat_input'
                  ? t('mainConv.supervise.sourceChat')
                  : t('mainConv.supervise.sourceTopBar')}
              </span>
              <span className="loop-supervise-receipt-text">{summarizeReceipt(supervisionUi.receipt)}</span>
            </div>
          )}

          {loopRecentEvents.length > 0 && (
            <div className="loop-supervise-events" data-testid="loop-supervise-events">
              <span className="loop-supervise-kv-label">{t('mainConv.supervise.recentEventsLabel')}</span>
              <ul className="loop-supervise-event-list">
                {loopRecentEvents.map((ev) => (
                  <li key={ev.id} data-task-id={ev.taskId ?? undefined}>{ev.detail}</li>
                ))}
              </ul>
            </div>
          )}

          <div className="loop-supervise-panel-footer">
            {pendingCount > 0 && (
              <button
                type="button"
                className="main-dock-action-btn is-primary"
                data-testid="loop-supervise-open-approvals"
                onClick={onOpenApprovals}
              >
                {t('mainConv.supervise.handleApprovals', pendingCount)}
              </button>
            )}
            {hasAnyLoopGrant && (
              <button
                type="button"
                className="main-dock-action-btn"
                data-testid="loop-supervise-revoke-btn"
                disabled={supervisionUi.busy}
                onClick={() => void runSupervision('revoke', 'top_bar')}
              >
                {t('mainConv.supervise.revokeLoop')}
              </button>
            )}
          </div>
        </div>
      )}
    </section>
  );
}
