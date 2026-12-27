import { useState, type CSSProperties, type PointerEvent } from 'react';
import { EFFORT_LABELS } from '../permissions';
import { t } from '../i18n';

interface Props {
  levels: string[];
  value: string | null;
  onChange: (value: string | null) => void;
  onPreview: (value: string | null | undefined) => void;
  /** Steward saves only explicit provider levels; Calli keeps its implicit default first stop. */
  includeDefault?: boolean;
  /** Lock all pointer/keyboard changes while a handoff request is in flight. */
  disabled?: boolean;
}

/**
 * A discrete, pointer- and keyboard-operated slider. Dragging previews; releasing commits once.
 * The thumb follows the finger between the levels and settles on the nearest one when let go.
 */
export function EffortSlider({ levels, value, onChange, onPreview, includeDefault = true, disabled = false }: Props) {
  const options = includeDefault ? [null, ...levels] : [...levels];
  // A single stop (e.g. includeDefault=false with one level) must clamp to index 0,
  // never Math.max(1, ...): index 1 would read options[1] === undefined.
  const maxIndex = Math.max(0, options.length - 1);
  // Where the finger is, in levels (fractional); null when not dragging.
  const [dragAt, setDragAt] = useState<number | null>(null);
  const rawIndex = options.indexOf(value);
  const unset = rawIndex < 0;
  const index = dragAt === null ? Math.max(0, Math.min(maxIndex, rawIndex)) : Math.max(0, Math.min(maxIndex, Math.round(dragAt)));
  const at = dragAt ?? index;
  const label = (i: number) => options[i] === null ? t('pickers.default') : (EFFORT_LABELS[options[i]!] ?? options[i]!);
  const position = (i: number) => `${maxIndex === 0 ? 0 : i / maxIndex * 100}%`;
  const fraction = maxIndex === 0 ? 0 : at / maxIndex;
  const levelAt = (event: PointerEvent<HTMLDivElement>) => {
    const rail = event.currentTarget.querySelector('.effort-rail')!.getBoundingClientRect();
    if (maxIndex === 0 || rail.width <= 0) return 0;
    return Math.max(0, Math.min(maxIndex, (event.clientX - rail.left) / rail.width * maxIndex));
  };
  const preview = (level: number) => { setDragAt(level); onPreview(options[Math.round(level)]); };
  const clear = () => { setDragAt(null); onPreview(undefined); };
  return (
    <div
      className={`effort-slider${options[index] === null || (dragAt === null && unset) ? ' is-default' : ''}${dragAt === null ? '' : ' dragging'}${disabled ? ' is-disabled' : ''}`}
      role="slider"
      aria-disabled={disabled || undefined}
      tabIndex={disabled ? -1 : 0}
      aria-label={t('effort.label')}
      aria-valuemin={0}
      aria-valuemax={maxIndex}
      aria-valuenow={index}
      aria-valuetext={dragAt === null && unset ? t('pickers.default') : label(index)}
      aria-orientation="horizontal"
      style={{ '--effort-position': position(at), '--effort-fraction': fraction } as CSSProperties}
      onPointerDown={(event) => {
        if (disabled || !event.isPrimary || event.button !== 0) return;
        event.preventDefault();
        event.currentTarget.focus();
        event.currentTarget.setPointerCapture(event.pointerId);
        preview(levelAt(event));
      }}
      onPointerMove={(event) => {
        if (!disabled && event.currentTarget.hasPointerCapture(event.pointerId)) preview(levelAt(event));
      }}
      onPointerUp={(event) => {
        if (!event.currentTarget.hasPointerCapture(event.pointerId)) return;
        if (!disabled) onChange(options[Math.round(levelAt(event))]);
        clear();
        event.currentTarget.releasePointerCapture(event.pointerId);
      }}
      onPointerCancel={clear}
      onLostPointerCapture={clear}
      onKeyDown={(event) => {
        if (disabled) return;
        let next = index;
        if (event.key === 'ArrowRight' || event.key === 'ArrowUp') next++;
        else if (event.key === 'ArrowLeft' || event.key === 'ArrowDown') next--;
        else if (event.key === 'Home') next = 0;
        else if (event.key === 'End') next = maxIndex;
        else return;
        event.preventDefault();
        onChange(options[Math.max(0, Math.min(maxIndex, next))]);
      }}
    >
      <div className="effort-fill" />
      <div className="effort-rail">
        {options.map((option, i) => (
          <span key={option ?? 'default'} className={`effort-dot${(dragAt !== null ? i <= at : (!unset && i <= at)) ? ' filled' : ''}`} style={{ left: position(i) }} title={label(i)} />
        ))}
        <span className="effort-thumb" />
      </div>
    </div>
  );
}
