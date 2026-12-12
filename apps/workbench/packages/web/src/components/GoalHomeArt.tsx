import { memo, useId } from 'react';

const hills = [
  'M-8 192Q84 184 182 126C240 91 241 133 315 98S410 86 470 60Q520 42 571 70',
  'M-8 213C116 213 153 132 240 145S369 104 441 107Q492 110 570 68',
  'M-8 241C106 223 183 218 254 166S343 72 407 72C453 72 482 142 570 117',
  'M-8 268Q118 180 254 198C397 218 438 126 570 138',
  'M-8 294Q106 224 298 234C416 241 473 164 570 176',
];

/** Decorative contours. Flag and trail positions never encode measured progress. */
export const GoalLandscape = memo(function GoalLandscape() {
  const id = useId();
  return <svg className="goal-home-hills" aria-hidden="true" viewBox="0 0 560 228" fill="none" strokeLinecap="round">
    <defs>
      <linearGradient id={id}><stop stopColor="var(--goal-sky)" /><stop offset=".68" stopColor="var(--goal-sky)" stopOpacity="0" /></linearGradient>
    </defs>
    <circle cx="371" cy="84" r="78" fill="var(--surface)" opacity=".44" />
    {[40, 63, 86].map(r => <circle key={r} cx="406" cy="72" r={r} stroke="var(--surface)" />)}
    <path d="M225 73q6-1 9 3 2-6 8-7m8-12q4 0 6 3 1-4 6-5m-62 36q4-1 7 2 1-4 5-5" stroke="currentColor" strokeWidth="1.55" />
    {hills.map((d, layer) => <g key={d}>
      <path d={d + 'V340H-8Z'} fill={`color-mix(in srgb, currentColor ${12 + layer * 13}%, var(--surface))`} />
      <g stroke="currentColor" strokeWidth=".75" opacity={0.2 + layer * 0.1}>
        {Array.from({ length: 35 }, (_, i) =>
          <path key={i} d={d} transform={`translate(${-i * 0.25} ${i * 3.5}) skewY(${(layer % 2 ? 1 : -1) * i * 0.085})`} />)}
      </g>
    </g>)}
    <g stroke="var(--on-color)" strokeWidth="3">
      <path d="M98 236C165 170 315 214 307 171S244 140 330 119 394 99 406 72" strokeDasharray="4 7" />
      <g fill="currentColor"><circle cx="307" cy="171" r="6" /><circle cx="330" cy="119" r="5" /><circle cx="406" cy="72" r="6" /></g>
    </g>
    <rect width="360" height="228" fill={`url(#${id})`} />
    <path d="M406 71V21" stroke="currentColor" strokeWidth="3" />
    <path d="M407 23c17-11 27 11 46 0l-8 13 7 9c-17 10-29-10-45 0Z" fill="currentColor" />
  </svg>;
});

export function IdeaArt({ index }: { index: number }) {
  return <svg viewBox="0 0 64 64" aria-hidden="true" fill="currentColor" fillOpacity=".04" stroke="currentColor" strokeWidth="1.15" strokeOpacity=".78">
    {Array.from({ length: 12 }, (_, i) => {
      switch (index) {
        case 0: return <rect key={i} x={11 + i * 1.1} y={23 - i * 1.3} width="31" height="31" rx="6" transform={`rotate(${-31 + i * 3} 32 32)`} />;
        case 1: return <ellipse key={i} cx="32" cy="32" rx="27" ry="11" transform={`rotate(${i * 15} 32 32)`} />;
        case 2: return <circle key={i} cx={19 + i * 2} cy={42 - i * 1.8} r={10 + i * 0.85} />;
        case 3: return <path key={i} d={`M5 ${19 + i * 3}q13-22 27 0t27 0`} />;
        case 4: return <path key={i} d="M32 5 58 50H6Z" transform={`rotate(${i * 6} 32 32) scale(.92) translate(3 3)`} />;
        default: return <ellipse key={i} cx="32" cy={11 + i * 3.6} rx={11 + 11 * Math.sin(i / 11 * Math.PI)} ry="7" />;
      }
    })}
  </svg>;
}
