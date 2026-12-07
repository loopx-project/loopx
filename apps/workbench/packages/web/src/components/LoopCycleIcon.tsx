import { useId } from 'react';

/**
 * LoopX dedicated 3D sculptural Mobius infinity loop vector icon with state-driven SVG animation.
 *
 * Geometry & shading:
 * - Organic Bernoulli-blended horizontal lemniscate inside a 64x64 viewBox.
 * - Variable-width ribbon silhouette (broader outer bowls tapering subtly through the center twist)
 *   for genuine Mobius perspective thickness.
 * - Explicit back-to-front layered over-under crossing:
 *   1. Back underpass strand (darker recessed center trough + cylindrical top/bottom lighting +
 *      cast Ambient Occlusion shadow thrown by the front bridge).
 *   2. Back-strand parallax light comet (`pathLength="50"`), physically occluded behind the front
 *      bridge when passing through the center underpass tunnel.
 *   3. Subtle crossing bevel rim keeping over-under separation razor-sharp down to 15-16px.
 *   4. Front overpass strand (elevated lit center crest + continuous upper-left specular ridge +
 *      shaded underside bevel).
 *   5. Front-strand parallax light comet synchronized to the exact 100-unit closed cycle so the
 *      pulse glides seamlessly over the front bridge and dives behind it without seams.
 * - Uses React `useId()` to scope all SVG `<defs>` IDs per instance so multiple icons on the same
 *   page never collide.
 */
export type LoopCycleState = 'idle' | 'settled' | 'running' | 'needs_you';

export interface LoopCycleIconProps {
  state?: LoopCycleState;
  size?: number;
  className?: string;
  /** Accessible status label; when omitted the icon is treated as decorative (`aria-hidden`). */
  label?: string;
}

const BACK_FILL =
  'M 2.81 28.73 L 2.63 30.65 L 2.61 32.58 L 2.72 34.51 L 2.98 36.41 L 3.38 38.26 L 3.93 40.05 L 4.62 41.75 L 5.48 43.35 L 6.49 44.83 L 7.69 46.15 L 9.05 47.29 L 10.58 48.2 L 12.23 48.84 L 13.95 49.19 L 15.67 49.23 L 17.33 49.01 L 18.91 48.58 L 20.39 47.97 L 21.8 47.22 L 23.14 46.35 L 24.42 45.39 L 25.66 44.34 L 26.87 43.23 L 28.05 42.05 L 29.21 40.84 L 30.35 39.58 L 31.48 38.3 L 32.6 37 L 33.71 35.7 L 34.81 34.4 L 35.91 33.12 L 37 31.87 L 38.09 30.67 L 39.17 29.51 L 40.24 28.42 L 41.29 27.4 L 42.33 26.48 L 43.34 25.65 L 44.31 24.95 L 45.23 24.36 L 46.09 23.91 L 46.86 23.6 L 47.53 23.42 L 48.07 23.35 L 48.49 23.37 L 48.79 23.45 L 49.03 23.56 L 49.24 23.71 L 49.47 23.93 L 49.76 24.25 L 50.08 24.71 L 50.43 25.32 L 50.78 26.08 L 51.1 26.99 L 51.37 28.02 L 51.59 29.16 L 51.73 30.37 L 51.8 31.62 L 51.78 32.88 L 51.68 34.12 L 61.19 35.27 L 61.37 33.35 L 61.39 31.42 L 61.28 29.49 L 61.02 27.59 L 60.62 25.74 L 60.07 23.95 L 59.38 22.25 L 58.52 20.65 L 57.51 19.17 L 56.31 17.85 L 54.95 16.71 L 53.42 15.8 L 51.77 15.16 L 50.05 14.81 L 48.33 14.77 L 46.67 14.99 L 45.09 15.42 L 43.61 16.03 L 42.2 16.78 L 40.86 17.65 L 39.58 18.61 L 38.34 19.66 L 37.13 20.77 L 35.95 21.95 L 34.79 23.16 L 33.65 24.42 L 32.52 25.7 L 31.4 27 L 30.29 28.3 L 29.19 29.6 L 28.09 30.88 L 27 32.13 L 25.91 33.33 L 24.83 34.49 L 23.76 35.58 L 22.71 36.6 L 21.67 37.52 L 20.66 38.35 L 19.69 39.05 L 18.77 39.64 L 17.91 40.09 L 17.14 40.4 L 16.47 40.58 L 15.93 40.65 L 15.51 40.63 L 15.21 40.55 L 14.97 40.44 L 14.76 40.29 L 14.53 40.07 L 14.24 39.75 L 13.92 39.29 L 13.57 38.68 L 13.22 37.92 L 12.9 37.01 L 12.63 35.98 L 12.41 34.84 L 12.27 33.63 L 12.2 32.38 L 12.22 31.12 L 12.32 29.88 Z';

const FRONT_FILL =
  'M 51.68 29.88 L 51.78 31.12 L 51.8 32.38 L 51.73 33.63 L 51.59 34.84 L 51.37 35.98 L 51.1 37.01 L 50.78 37.92 L 50.43 38.68 L 50.08 39.29 L 49.76 39.75 L 49.47 40.07 L 49.24 40.29 L 49.03 40.44 L 48.79 40.55 L 48.49 40.63 L 48.07 40.65 L 47.53 40.58 L 46.86 40.4 L 46.09 40.09 L 45.23 39.64 L 44.31 39.05 L 43.34 38.35 L 42.33 37.52 L 41.29 36.6 L 40.24 35.58 L 39.17 34.49 L 38.09 33.33 L 37 32.13 L 35.91 30.88 L 34.81 29.6 L 33.71 28.3 L 32.6 27 L 31.48 25.7 L 30.35 24.42 L 29.21 23.16 L 28.05 21.95 L 26.87 20.77 L 25.66 19.66 L 24.42 18.61 L 23.14 17.65 L 21.8 16.78 L 20.39 16.03 L 18.91 15.42 L 17.33 14.99 L 15.67 14.77 L 13.95 14.81 L 12.23 15.16 L 10.58 15.8 L 9.05 16.71 L 7.69 17.85 L 6.49 19.17 L 5.48 20.65 L 4.62 22.25 L 3.93 23.95 L 3.38 25.74 L 2.98 27.59 L 2.72 29.49 L 2.61 31.42 L 2.63 33.35 L 2.81 35.27 L 12.32 34.12 L 12.22 32.88 L 12.2 31.62 L 12.27 30.37 L 12.41 29.16 L 12.63 28.02 L 12.9 26.99 L 13.22 26.08 L 13.57 25.32 L 13.92 24.71 L 14.24 24.25 L 14.53 23.93 L 14.76 23.71 L 14.97 23.56 L 15.21 23.45 L 15.51 23.37 L 15.93 23.35 L 16.47 23.42 L 17.14 23.6 L 17.91 23.91 L 18.77 24.36 L 19.69 24.95 L 20.66 25.65 L 21.67 26.48 L 22.71 27.4 L 23.76 28.42 L 24.83 29.51 L 25.91 30.67 L 27 31.87 L 28.09 33.12 L 29.19 34.4 L 30.29 35.7 L 31.4 37 L 32.52 38.3 L 33.65 39.58 L 34.79 40.84 L 35.95 42.05 L 37.13 43.23 L 38.34 44.34 L 39.58 45.39 L 40.86 46.35 L 42.2 47.22 L 43.61 47.97 L 45.09 48.58 L 46.67 49.01 L 48.33 49.23 L 50.05 49.19 L 51.77 48.84 L 53.42 48.2 L 54.95 47.29 L 56.31 46.15 L 57.51 44.83 L 58.52 43.35 L 59.38 41.75 L 60.07 40.05 L 60.62 38.26 L 61.02 36.41 L 61.28 34.51 L 61.39 32.58 L 61.37 30.65 L 61.19 28.73 Z';

const BRIDGE_FILL =
  'M 49.02 40.44 L 48.77 40.56 L 48.44 40.64 L 47.97 40.64 L 47.37 40.55 L 46.62 40.31 L 45.77 39.93 L 44.83 39.39 L 43.82 38.71 L 42.77 37.89 L 41.68 36.95 L 40.56 35.9 L 39.43 34.77 L 38.29 33.55 L 37.14 32.28 L 35.98 30.95 L 34.81 29.6 L 33.64 28.22 L 32.46 26.84 L 31.27 25.46 L 30.07 24.11 L 28.85 22.79 L 27.62 21.51 L 26.36 20.29 L 25.06 19.14 L 23.72 18.07 L 22.32 17.11 L 20.86 16.26 L 19.31 15.57 L 17.66 15.06 L 15.91 14.78 L 14.09 14.8 L 12.27 15.15 L 14.98 23.56 L 15.23 23.44 L 15.56 23.36 L 16.03 23.36 L 16.63 23.45 L 17.38 23.69 L 18.23 24.07 L 19.17 24.61 L 20.18 25.29 L 21.23 26.11 L 22.32 27.05 L 23.44 28.1 L 24.57 29.23 L 25.71 30.45 L 26.86 31.72 L 28.02 33.05 L 29.19 34.4 L 30.36 35.78 L 31.54 37.16 L 32.73 38.54 L 33.93 39.89 L 35.15 41.21 L 36.38 42.49 L 37.64 43.71 L 38.94 44.86 L 40.28 45.93 L 41.68 46.89 L 43.14 47.74 L 44.69 48.43 L 46.34 48.94 L 48.09 49.22 L 49.91 49.2 L 51.73 48.85 Z';

const BRIDGE_AO =
  'M 47.88 38.63 L 47.39 38.51 L 46.8 38.28 L 46.11 37.93 L 45.35 37.48 L 44.54 36.91 L 43.69 36.25 L 42.8 35.5 L 41.89 34.66 L 40.97 33.75 L 40.02 32.78 L 39.07 31.76 L 38.11 30.69 L 37.14 29.58 L 36.16 28.44 L 35.18 27.29 L 34.19 26.12 L 33.19 24.95 L 32.18 23.78 L 31.16 22.62 L 30.12 21.47 L 29.06 20.35 L 27.97 19.27 L 26.86 18.22 L 25.7 17.21 L 24.49 16.26 L 23.22 15.38 L 21.87 14.57 L 20.43 13.87 L 16.12 25.37 L 16.61 25.49 L 17.2 25.72 L 17.89 26.07 L 18.65 26.52 L 19.46 27.09 L 20.31 27.75 L 21.2 28.5 L 22.11 29.34 L 23.03 30.25 L 23.98 31.22 L 24.93 32.24 L 25.89 33.31 L 26.86 34.42 L 27.84 35.56 L 28.82 36.71 L 29.81 37.88 L 30.81 39.05 L 31.82 40.22 L 32.84 41.38 L 33.88 42.53 L 34.94 43.65 L 36.03 44.73 L 37.14 45.78 L 38.3 46.79 L 39.51 47.74 L 40.78 48.62 L 42.13 49.43 L 43.57 50.13 Z';

const BACK_RIM =
  'M 6.65 30.35 L 6.73 32.23 L 6.96 34.06 L 7.34 35.81 L 7.86 37.44 L 8.52 38.9 L 9.29 40.19 L 10.18 41.26 L 11.15 42.11 L 12.21 42.74 L 13.33 43.12 L 14.5 43.28 L 15.72 43.21 L 16.97 42.92 L 18.24 42.43 L 19.53 41.76 L 20.83 40.92 L 22.13 39.93 L 23.44 38.8 L 24.74 37.56 L 26.05 36.23 L 27.35 34.83 L 28.65 33.37 L 29.95 31.87 L 31.25 30.35 L 32.55 28.83 L 33.85 27.33 L 35.15 25.87 L 36.45 24.47 L 37.76 23.14 L 39.06 21.9 L 40.37 20.77 L 41.67 19.78 L 42.97 18.94 L 44.26 18.27 L 45.53 17.78 L 46.78 17.49 L 48 17.42 L 49.17 17.58 L 50.29 17.96 L 51.35 18.59 L 52.32 19.44 L 53.21 20.51 L 53.98 21.8 L 54.64 23.26 L 55.16 24.89 L 55.54 26.64 L 55.77 28.47 L 55.85 30.35';

const FRONT_RIM =
  'M 55.75 30.15 L 55.67 32.03 L 55.44 33.86 L 55.06 35.61 L 54.54 37.24 L 53.88 38.7 L 53.11 39.99 L 52.22 41.06 L 51.25 41.91 L 50.19 42.54 L 49.07 42.92 L 47.9 43.08 L 46.68 43.01 L 45.43 42.72 L 44.16 42.23 L 42.87 41.56 L 41.57 40.72 L 40.27 39.73 L 38.96 38.6 L 37.66 37.36 L 36.35 36.03 L 35.05 34.63 L 33.75 33.17 L 32.45 31.67 L 31.15 30.15 L 29.85 28.63 L 28.55 27.13 L 27.25 25.67 L 25.95 24.27 L 24.64 22.94 L 23.34 21.7 L 22.03 20.57 L 20.73 19.58 L 19.43 18.74 L 18.14 18.07 L 16.87 17.58 L 15.62 17.29 L 14.4 17.22 L 13.23 17.38 L 12.11 17.76 L 11.05 18.39 L 10.08 19.24 L 9.19 20.31 L 8.42 21.6 L 7.76 23.06 L 7.24 24.69 L 6.86 26.44 L 6.63 28.27 L 6.55 30.15';

const BACK_UNDERSIDE =
  'M 8.35 33.95 L 8.43 35.83 L 8.66 37.66 L 9.04 39.41 L 9.56 41.04 L 10.22 42.5 L 10.99 43.79 L 11.88 44.86 L 12.85 45.71 L 13.91 46.34 L 15.03 46.72 L 16.2 46.88 L 17.42 46.81 L 18.67 46.52 L 19.94 46.03 L 21.23 45.36 L 22.53 44.52 L 23.83 43.53 L 25.14 42.4 L 26.44 41.16 L 27.75 39.83 L 29.05 38.43 L 30.35 36.97 L 31.65 35.47 L 32.95 33.95 L 34.25 32.43 L 35.55 30.93 L 36.85 29.47 L 38.15 28.07 L 39.46 26.74 L 40.76 25.5 L 42.07 24.37 L 43.37 23.38 L 44.67 22.54 L 45.96 21.87 L 47.23 21.38 L 48.48 21.09 L 49.7 21.02 L 50.87 21.18 L 51.99 21.56 L 53.05 22.19 L 54.02 23.04 L 54.91 24.11 L 55.68 25.4 L 56.34 26.86 L 56.86 28.49 L 57.24 30.24 L 57.47 32.07 L 57.55 33.95';

const FRONT_UNDERSIDE =
  'M 57.55 34.05 L 57.47 35.93 L 57.24 37.76 L 56.86 39.51 L 56.34 41.14 L 55.68 42.6 L 54.91 43.89 L 54.02 44.96 L 53.05 45.81 L 51.99 46.44 L 50.87 46.82 L 49.7 46.98 L 48.48 46.91 L 47.23 46.62 L 45.96 46.13 L 44.67 45.46 L 43.37 44.62 L 42.07 43.63 L 40.76 42.5 L 39.46 41.26 L 38.15 39.93 L 36.85 38.53 L 35.55 37.07 L 34.25 35.57 L 32.95 34.05 L 31.65 32.53 L 30.35 31.03 L 29.05 29.57 L 27.75 28.17 L 26.44 26.84 L 25.14 25.6 L 23.83 24.47 L 22.53 23.48 L 21.23 22.64 L 19.94 21.97 L 18.67 21.48 L 17.42 21.19 L 16.2 21.12 L 15.03 21.28 L 13.91 21.66 L 12.85 22.29 L 11.88 23.14 L 10.99 24.21 L 10.22 25.5 L 9.56 26.96 L 9.04 28.59 L 8.66 30.34 L 8.43 32.17 L 8.35 34.05';

const BACK_CENTER =
  'M 7.4 32 L 7.47 33.73 L 7.66 35.43 L 7.99 37.07 L 8.44 38.6 L 9 40.01 L 9.67 41.27 L 10.44 42.36 L 11.29 43.27 L 12.22 43.98 L 13.21 44.5 L 14.26 44.81 L 15.34 44.93 L 16.47 44.86 L 17.62 44.6 L 18.79 44.17 L 19.98 43.58 L 21.18 42.84 L 22.38 41.97 L 23.58 40.99 L 24.79 39.89 L 26 38.71 L 27.2 37.46 L 28.4 36.14 L 29.6 34.79 L 30.8 33.4 L 32 32 L 33.2 30.6 L 34.4 29.21 L 35.6 27.86 L 36.8 26.54 L 38 25.29 L 39.21 24.11 L 40.42 23.01 L 41.62 22.03 L 42.82 21.16 L 44.02 20.42 L 45.21 19.83 L 46.38 19.4 L 47.53 19.14 L 48.66 19.07 L 49.74 19.19 L 50.79 19.5 L 51.78 20.02 L 52.71 20.73 L 53.56 21.64 L 54.33 22.73 L 55 23.99 L 55.56 25.4 L 56.01 26.93 L 56.34 28.57 L 56.53 30.27 L 56.6 32';

const FRONT_CENTER =
  'M 56.6 32 L 56.53 33.73 L 56.34 35.43 L 56.01 37.07 L 55.56 38.6 L 55 40.01 L 54.33 41.27 L 53.56 42.36 L 52.71 43.27 L 51.78 43.98 L 50.79 44.5 L 49.74 44.81 L 48.66 44.93 L 47.53 44.86 L 46.38 44.6 L 45.21 44.17 L 44.02 43.58 L 42.82 42.84 L 41.62 41.97 L 40.42 40.99 L 39.21 39.89 L 38 38.71 L 36.8 37.46 L 35.6 36.14 L 34.4 34.79 L 33.2 33.4 L 32 32 L 30.8 30.6 L 29.6 29.21 L 28.4 27.86 L 27.2 26.54 L 26 25.29 L 24.79 24.11 L 23.58 23.01 L 22.38 22.03 L 21.18 21.16 L 19.98 20.42 L 18.79 19.83 L 17.62 19.4 L 16.47 19.14 L 15.34 19.07 L 14.26 19.19 L 13.21 19.5 L 12.22 20.02 L 11.29 20.73 L 10.44 21.64 L 9.67 22.73 L 9 23.99 L 8.44 25.4 L 7.99 26.93 L 7.66 28.57 L 7.47 30.27 L 7.4 32';

export function LoopCycleIcon({ state = 'idle', size = 16, className, label }: LoopCycleIconProps) {
  const rawId = useId();
  const uid = `lm-${rawId.replace(/[^a-zA-Z0-9_-]/g, '')}`;
  const isRunning = state === 'running';
  const isNeedsYou = state === 'needs_you';
  const isCompact = size <= 20;
  const cls = ['loop-cycle-icon', `is-${state}`, isCompact ? 'is-compact' : 'is-hero', className]
    .filter(Boolean)
    .join(' ');

  return (
    <svg
      className={cls}
      data-testid="loop-cycle-icon"
      data-loop-cycle-state={state}
      data-loop-cycle-style="mobius-3d"
      width={size}
      height={size}
      viewBox="0 0 64 64"
      fill="none"
      role={label ? 'img' : undefined}
      aria-label={label}
      aria-hidden={label ? undefined : true}
    >
      <defs>
        <linearGradient id={`${uid}-bg`} x1="6" y1="32" x2="58" y2="32" gradientUnits="userSpaceOnUse">
          <stop offset="0%" stopColor="var(--loop-3d-edge)" />
          <stop offset="28%" stopColor="var(--loop-3d-edge)" />
          <stop offset="50%" stopColor="var(--loop-3d-back-core)" />
          <stop offset="72%" stopColor="var(--loop-3d-edge)" />
          <stop offset="100%" stopColor="var(--loop-3d-edge)" />
        </linearGradient>
        <linearGradient id={`${uid}-fg`} x1="6" y1="32" x2="58" y2="32" gradientUnits="userSpaceOnUse">
          <stop offset="0%" stopColor="var(--loop-3d-edge)" />
          <stop offset="22%" stopColor="var(--loop-3d-edge)" />
          <stop offset="50%" stopColor="var(--loop-3d-front-crest)" />
          <stop offset="78%" stopColor="var(--loop-3d-edge)" />
          <stop offset="100%" stopColor="var(--loop-3d-edge)" />
        </linearGradient>
        <linearGradient id={`${uid}-cyl`} x1="32" y1="15" x2="32" y2="49" gradientUnits="userSpaceOnUse">
          <stop offset="0%" stopColor="var(--loop-3d-vert-top)" />
          <stop offset="48%" stopColor="rgba(255, 255, 255, 0)" />
          <stop offset="100%" stopColor="var(--loop-3d-vert-bot)" />
        </linearGradient>
        <radialGradient id={`${uid}-ao`} cx="32" cy="32" r="14.5" gradientUnits="userSpaceOnUse">
          <stop offset="0%" stopColor="var(--loop-3d-ao)" />
          <stop offset="62%" stopColor="var(--loop-3d-ao)" stopOpacity={0.55} />
          <stop offset="100%" stopColor="var(--loop-3d-ao)" stopOpacity={0} />
        </radialGradient>
        <clipPath id={`${uid}-back-clip`}>
          <path d={BACK_FILL} />
        </clipPath>
        <clipPath id={`${uid}-front-clip`}>
          <path d={FRONT_FILL} />
        </clipPath>
        {!isCompact && (
          <filter id={`${uid}-blur`} x="-20%" y="-20%" width="140%" height="140%">
            <feGaussianBlur stdDeviation={1.45} />
          </filter>
        )}
      </defs>

      {/* Layer 1: Back underpass 3D ribbon strand (recesses behind the center crossing) */}
      <g className="loop-cycle-layer-back" clipPath={`url(#${uid}-back-clip)`}>
        <path className="loop-cycle-track loop-cycle-back-body" d={BACK_FILL} fill={`url(#${uid}-bg)`} />
        <path d={BACK_FILL} fill={`url(#${uid}-cyl)`} />
        <path
          d={BACK_UNDERSIDE}
          stroke="var(--loop-3d-shade)"
          strokeWidth={3}
          strokeLinecap="round"
          filter={isCompact ? undefined : `url(#${uid}-blur)`}
        />
        <path d={BACK_RIM} stroke="var(--loop-3d-back-rim)" strokeWidth={1.35} strokeLinecap="round" />
        {isRunning && (
          <>
            <path
              className="loop-cycle-back-flow loop-cycle-flow-tail"
              d={BACK_CENTER}
              pathLength={50}
              stroke="var(--loop-3d-back-pulse-tail)"
              strokeWidth={5.6}
              strokeLinecap="round"
            />
            <path
              className="loop-cycle-back-core loop-cycle-flow-head"
              d={BACK_CENTER}
              pathLength={50}
              stroke="var(--loop-3d-back-pulse-core)"
              strokeWidth={2.4}
              strokeLinecap="round"
            />
          </>
        )}
        {/* Ambient occlusion cast shadow thrown by the foreground bridge onto the recessed back strand */}
        <path
          className="loop-cycle-ao-shadow"
          d={BRIDGE_AO}
          fill={`url(#${uid}-ao)`}
          filter={isCompact ? undefined : `url(#${uid}-blur)`}
        />
      </g>

      {/* Micro bevel rim separating foreground overpass from recessed back underpass */}
      <path
        className="loop-cycle-bridge-seam"
        d={BRIDGE_FILL}
        fill="none"
        stroke="var(--loop-3d-gap)"
        strokeWidth={isCompact ? 1.55 : 0.85}
        strokeLinejoin="round"
      />

      {/* Layer 2: Front overpass 3D ribbon strand (elevated lit bridge with specular highlight ridge) */}
      <g className="loop-cycle-layer-front" clipPath={`url(#${uid}-front-clip)`}>
        <path className="loop-cycle-front-body" d={FRONT_FILL} fill={`url(#${uid}-fg)`} />
        <path d={FRONT_FILL} fill={`url(#${uid}-cyl)`} />
        <path
          d={FRONT_UNDERSIDE}
          stroke="var(--loop-3d-shade)"
          strokeWidth={3.1}
          strokeLinecap="round"
          filter={isCompact ? undefined : `url(#${uid}-blur)`}
        />
        <path d={FRONT_RIM} stroke="var(--loop-3d-rim)" strokeWidth={1.65} strokeLinecap="round" />
        {isRunning && (
          <>
            <path
              className="loop-cycle-front-flow loop-cycle-flow-tail"
              d={FRONT_CENTER}
              pathLength={50}
              stroke="var(--loop-3d-pulse-tail)"
              strokeWidth={6}
              strokeLinecap="round"
            />
            <path
              className="loop-cycle-front-core loop-cycle-flow-head"
              d={FRONT_CENTER}
              pathLength={50}
              stroke="var(--loop-3d-pulse-core)"
              strokeWidth={2.7}
              strokeLinecap="round"
            />
          </>
        )}
      </g>

      {/* Calm warm specular breath jewel on the front bridge center when waiting on owner input */}
      {isNeedsYou && (
        <circle
          className="loop-cycle-pause-dot"
          cx={32}
          cy={32}
          r={2.75}
          fill="var(--loop-3d-needs-dot)"
        />
      )}
    </svg>
  );
}
