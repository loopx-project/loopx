import { StewardConversation, type StewardWaitingItem } from './StewardConversation';
import type { DraftNote } from './Composer';
import type { EntityTarget } from './EntityMarkdown';
import type { EntityLinkItem } from '../markdown-links';
import type { Api, StewardLedgerItem, StewardLedgerSnapshot, StewardSurfaceSnapshot } from '../api';
import type { LoopxStatusFailure } from '../loopx/status';
import type { StewardBoardLaneId, StewardBoardModel } from '../loopx/steward-board';

/** The steward stays chat-first; the app owns its shared top-right on-demand board and side peek. */
export function StewardPage({
  token,
  failure,
  deferSessionOpen = false,
  api,
  ledger,
  ledgerCapture = true,
  surface,
  onRefreshSurface,
  boardModel,
  onOpenBoard,
  boardOpen = false,
  onPeekSession,
  waitingGoals,
  entities,
  onOpenEntity,
  stewardGoalId,
  stewardMonitorCount,
  onOpenGoal,
  onOpenThread,
  onOpenGoalsOverview,
  noteTargetKey,
  note,
  onNoteConsumed,
  onNotesChange,
}: {
  token: string | undefined;
  failure: LoopxStatusFailure | null;
  deferSessionOpen?: boolean;
  api?: Api;
  ledger?: StewardLedgerSnapshot | null;
  ledgerCapture?: boolean;
  surface?: StewardSurfaceSnapshot | null;
  onRefreshSurface?: () => void;
  boardModel?: StewardBoardModel | null;
  onOpenBoard?: (lane?: StewardBoardLaneId) => void;
  boardOpen?: boolean;
  onPeekSession?: (target: StewardLedgerItem['jumpTarget'], title?: string) => void;
  waitingGoals?: StewardWaitingItem[];
  entities?: readonly EntityLinkItem[];
  onOpenEntity?: (target: EntityTarget) => void;
  stewardGoalId?: string | null;
  stewardMonitorCount?: number;
  onOpenGoal?: (goalId: string) => void;
  onOpenThread?: (threadId: string) => void;
  onOpenGoalsOverview?: () => void;
  noteTargetKey?: string;
  note?: (DraftNote & { nonce: number }) | null;
  onNoteConsumed?: (id: string) => void;
  onNotesChange?: (notes: DraftNote[]) => void;
}) {
  return <div className="steward-page is-chat">
    <StewardConversation
      token={token}
      failure={failure}
      deferSessionOpen={deferSessionOpen}
      api={api}
      ledger={ledger}
      ledgerCapture={ledgerCapture}
      surface={surface}
      onRefreshSurface={onRefreshSurface}
      boardModel={boardModel}
      onOpenBoard={onOpenBoard}
      boardOpen={boardOpen}
      onPeekSession={onPeekSession}
      waitingGoals={waitingGoals}
      entities={entities}
      onOpenEntity={onOpenEntity}
      stewardGoalId={stewardGoalId}
      stewardMonitorCount={stewardMonitorCount}
      onOpenGoal={onOpenGoal}
      onOpenThread={onOpenThread}
      onOpenGoalsOverview={onOpenGoalsOverview}
      noteTargetKey={noteTargetKey}
      note={note}
      onNoteConsumed={onNoteConsumed}
      onNotesChange={onNotesChange}
    />
  </div>;
}
