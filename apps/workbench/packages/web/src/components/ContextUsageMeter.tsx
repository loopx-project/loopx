import { UsageMeter } from './Pickers';
import { usageMeterData, type ContextUsageSnapshot } from '../loopx/context-usage';

/**
 * The Managed Loop / Steward context ring backed by Core's session
 * `context_usage` projection. It reuses Calli's exact `<UsageMeter>` and
 * Liquid Glass panel but never offers compact/totals actions these surfaces do
 * not wire: `api={null}` and no `onCompact`, so the card is read-only
 * (`% · used / window` plus the latest request's cache/input/output split).
 *
 * Renders nothing when Core reported no measurement, keeping legacy sessions
 * uncluttered.
 */
export function ContextUsageMeter({
  contextUsage,
  threadId,
  running = false,
}: {
  contextUsage: ContextUsageSnapshot | null | undefined;
  threadId: string;
  running?: boolean;
}) {
  const { usage, sample } = usageMeterData(contextUsage);
  if (!usage && !sample) return null;
  return (
    <UsageMeter
      usage={usage}
      sample={sample}
      api={null}
      threadId={threadId}
      running={running}
    />
  );
}
