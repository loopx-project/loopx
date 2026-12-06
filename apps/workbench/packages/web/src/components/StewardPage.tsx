import { StewardConversation, type StewardWaitingItem } from './StewardConversation';
import type { Api, StewardLedgerItem, StewardLedgerSnapshot } from '../api';
import type { LoopxStatusFailure } from '../loopx/status';

/** The steward stays chat-first; the app owns its shared top-right on-demand overview and side peek. */
export function StewardPage({
  token,
  failure,
  deferSessionOpen = false,
  api,
  ledger,
  ledgerCapture = true,
  onPeekSession,
  waitingGoals,
  stewardGoalId,
  stewardMonitorCount,
  onOpenGoal,
  onOpenThread,
  onOpenGoalsOverview,
}: {
  token: string | undefined;
  failure: LoopxStatusFailure | null;
  deferSessionOpen?: boolean;
  api?: Api;
  ledger?: StewardLedgerSnapshot | null;
  ledgerCapture?: boolean;
  onPeekSession?: (target: StewardLedgerItem['jumpTarget'], title?: string) => void;
  waitingGoals?: StewardWaitingItem[];
  stewardGoalId?: string | null;
  stewardMonitorCount?: number;
  onOpenGoal?: (goalId: string) => void;
  onOpenThread?: (threadId: string) => void;
  onOpenGoalsOverview?: () => void;
}) {
  return <div className="steward-page is-chat">
    <StewardConversation
      token={token}
      failure={failure}
      deferSessionOpen={deferSessionOpen}
      api={api}
      ledger={ledger}
      ledgerCapture={ledgerCapture}
      onPeekSession={onPeekSession}
      waitingGoals={waitingGoals}
      stewardGoalId={stewardGoalId}
      stewardMonitorCount={stewardMonitorCount}
      onOpenGoal={onOpenGoal}
      onOpenThread={onOpenThread}
      onOpenGoalsOverview={onOpenGoalsOverview}
    />
  </div>;
}
