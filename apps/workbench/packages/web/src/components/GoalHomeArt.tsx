import { memo, useId } from 'react';
import type { Direction, HomeScene } from '../loopx/goal-home';
import { IconFile, IconFlask, IconHand, IconList, IconPasteList, IconSearch, IconSliders, IconTarget } from './icons';

const ridges = [
  'M-8 148Q74 162 160 118T312 84T456 76Q516 48 568 80',
  'M-8 187C154 167 172 93 310 132S478 76 568 95',
  'M-8 211C116 196 214 230 322 131S437 88 568 124',
  'M-8 238C140 188 253 240 379 182S480 141 568 144',
];

export const GoalHorizon = memo(function GoalHorizon() {
  return <svg className="gs-horizon" aria-hidden="true" viewBox="0 -12 560 230" fill="none">
    <circle cx="433" cy="78" r="51" fill="var(--goal-paper)" opacity=".8" />
    {[61, 72, 84, 97].map(r => <circle key={r} cx="433" cy="78" r={r} stroke="currentColor" opacity=".14" />)}
    <path d="M427 52q7-2 10 3 2-6 9-7m13-16q5-1 7 3 2-5 7-5m-73 40q6-1 8 3 1-5 7-6" stroke="currentColor" strokeWidth="2" opacity=".85" />
    {ridges.map((d, layer) => <g key={d}>
      <path d={d + 'V250H-8Z'} fill="var(--gs-sky)" />
      <path d={d + 'V250H-8Z'} fill="currentColor" opacity={.13 + layer * .115} />
      {[0, 6, 13, 21, 30, 40, 51, 63].map(y => <path key={y} d={d} transform={'translate(0 ' + y + ')'} stroke="var(--goal-paper)" opacity=".48" />)}
    </g>)}
  </svg>;
});

/** The landmark names the kind of work. Neither its position nor the trail measures progress. */
function Landmark({ scene }: { scene: HomeScene }) {
  switch (scene) {
    case 'start': return <path d="M-23 0a23 23 0 0 1 46 0M0-34v-8m-24 18-6-6m54 6 6-6" />;
    case 'decision': return <path d="M0 0v-52m0 6h24l8 8-8 8H0m0 6h-21l-8 7 8 7H0" />;
    case 'observation': return <><circle cy="-28" r="15" /><path d="m12-16 13 13M-6-28h12m-6-6v12" /></>;
    case 'unavailable': return <path d="M-29-9h-2a11 11 0 0 1 0-22 18 18 0 0 1 34-5 14 14 0 0 1 3 27H-9m-1-20v8m0 6v1" />;
    case 'review': return <><path d="M0 0v-54m0 2q11 5 23 0t20 0v26q-10-5-20 0T0-26Z" /><path d="m13-38 5 5 11-12" /></>;
    case 'work': return <><path d="M0 0v-52" /><path fill="currentColor" d="M1-50c17-10 26 10 45 0l-9 13 7 9c-17 10-29-10-43 0Z" /></>;
  }
}

export const GoalLandscape = memo(function GoalLandscape({ scene }: { scene: HomeScene }) {
  const id = useId();
  return <svg className="goal-home-hills" aria-hidden="true" preserveAspectRatio="xMaxYMax meet" viewBox="0 0 560 218" fill="none" strokeLinecap="round" strokeLinejoin="round">
    <defs>
      <linearGradient id={id} x2="1" y2=".45">
        <stop stopColor="var(--surface)" /><stop offset="1" stopColor="currentColor" />
      </linearGradient>
    </defs>
    <circle cx="404" cy="76" r="69" fill="var(--surface)" opacity=".78" />
    {[85, 98, 111].map(r => <circle key={r} cx="404" cy="76" r={r} stroke="currentColor" opacity=".12" />)}
    <path d="M201 65q6-1 9 3 2-6 8-7m8-12q4 0 6 3 1-4 6-5m-62 36q4-1 7 2 1-4 5-5" stroke="currentColor" strokeWidth="2" />
    {ridges.map((d, layer) => <g key={d}>
      <path d={d + 'V280H-8Z'} fill="var(--goal-sky)" />
      <path d={d + 'V280H-8Z'} fill={`url(#${id})`} opacity={.2 + layer * .18} />
      {[0, 6, 13, 21, 30].map(y => <path key={y} d={d} transform={`translate(0 ${y})`} stroke="currentColor" opacity=".19" />)}
    </g>)}
    {scene !== 'unavailable' && <path className="goal-home-trail" d="M136 224C218 172 341 204 332 170S285 154 347 129Q406 109 404 73"
      stroke="var(--surface)" strokeWidth="4" strokeDasharray="4 9" />}
    <g transform="translate(404 73)" stroke="currentColor" strokeWidth="3.5">
      <g className="goal-home-landmark"><Landmark scene={scene} /></g>
      <circle r="6" fill="currentColor" stroke="var(--surface)" />
    </g>
  </svg>;
});

export function IdeaArt({ row }: { row: Direction }) {
  const Icon = row.task?.role === 'user' ? IconHand : row.destination === 'tasks' ? IconList
    : row.destination === 'files' ? IconFile : row.basis?.solutions ? IconSliders
    : row.basis?.table || row.destination === 'acceptance' ? IconPasteList
    : row.basis?.hypotheses ? IconFlask : row.basis?.evidence || row.basis?.metric ? IconSearch : IconTarget;
  return <span className="goal-home-symbol" aria-hidden="true"><Icon size={18} /></span>;
}
