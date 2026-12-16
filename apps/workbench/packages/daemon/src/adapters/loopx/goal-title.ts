/** Shared by default creation names and display-only cleanup of legacy Goals. */
export const GOAL_SUMMARY_PREFIX = /^(?:(推进目标直到满足|advance the goal until it is met)|(?:推进|执行|完成|处理|继续|跟进)?(?:当前)?(?:目标|任务|goal)(?:直到满足)?|(?:advance|continue|work\s+on|complete|execute|pursue)\s+(?:(?:this|the)\s+)?goal(?: until it is met)?|goal)\s*[:：\-–—]\s*/i;

export function compactGoalText(clean: string): string {
  const label = clean.replace(/^\[P[0-4]\]\s*/i, '').replace(GOAL_SUMMARY_PREFIX, '');
  return (label || clean).replace(
    /(^|[\s:：,，(\[「"'|`])(?:[a-z]:[\\/](?:[^\\/\s，。；：]+[\\/])*|\/(?:[^\\/\s，。；：]+\/)+)([^\\/\s，。；：]+)[\\/]?/giu,
    '$1$2',
  );
}
