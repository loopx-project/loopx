import { useId } from 'react';

/** LoopX orbital infinity mark, with motion only for running or owner-attention states. */
export type LoopCycleState = 'idle' | 'settled' | 'running' | 'needs_you';

export interface LoopCycleIconProps {
  state?: LoopCycleState;
  size?: number;
  className?: string;
  /** Accessible status label; when omitted the icon is treated as decorative (`aria-hidden`). */
  label?: string;
}

// Geometry shared with docs/assets/loopx-logo.svg; the app uses the mark without its icon card.
const ORBIT = 'M 148 400 C 148 250, 320 250, 400 400 C 480 550, 652 550, 652 400 C 652 250, 480 250, 400 400 C 320 550, 148 550, 148 400 Z';

export function LoopCycleIcon({ state = 'idle', size = 16, className, label }: LoopCycleIconProps) {
  const uid = `lo-${useId().replace(/[^a-zA-Z0-9_-]/g, '')}`;
  const cls = ['loop-cycle-icon', `is-${state}`, className]
    .filter(Boolean)
    .join(' ');

  return (
    <svg
      className={cls}
      data-testid="loop-cycle-icon"
      data-loop-cycle-state={state}
      data-loop-cycle-style="orbital-infinity"
      width={size}
      height={size}
      viewBox="0 0 800 800"
      fill="none"
      role={label ? 'img' : undefined}
      aria-label={label}
      aria-hidden={label ? undefined : true}
    >
      <defs>
        <linearGradient id={`${uid}-loop`} x1="148" y1="260" x2="652" y2="540" gradientUnits="userSpaceOnUse">
          <stop offset="0%" stopColor="var(--loop-orbit-start)" />
          <stop offset="50%" stopColor="var(--loop-orbit-mid)" />
          <stop offset="100%" stopColor="var(--loop-orbit-end)" />
        </linearGradient>
      </defs>
      <path className="loop-cycle-track" d={ORBIT} stroke={`url(#${uid}-loop)`} strokeWidth={68} strokeLinecap="round" strokeLinejoin="round" />
      {state === 'running' && (
        <path className="loop-cycle-flow" d={ORBIT} pathLength={100} stroke="var(--loop-orbit-flow)" strokeWidth={44} strokeLinecap="round" />
      )}
      <circle className={state === 'needs_you' ? 'loop-cycle-node loop-cycle-pause-dot' : 'loop-cycle-node'} cx={400} cy={400} r={22} fill={state === 'needs_you' ? 'var(--wb-amber-dot)' : 'var(--loop-node-center)'} />
      <circle className="loop-cycle-node" cx={212} cy={316} r={15} fill="var(--loop-node-start)" />
      <circle className="loop-cycle-node" cx={588} cy={484} r={15} fill="var(--loop-node-end)" />
    </svg>
  );
}
