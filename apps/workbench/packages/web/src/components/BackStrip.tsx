import { IconClose, IconCornerUpLeft } from './icons';

export interface BackStripProps {
  label: string;
  title?: string;
  dismissLabel: string;
  onBack: () => void;
  onDismiss: () => void;
}

/**
 * Quiet rectangular rounded bar at the top of a standalone child conversation, aligned with the
 * reading column, for returning to its parent conversation or dismissing until thread switch.
 */
export function BackStrip({ label, title, dismissLabel, onBack, onDismiss }: BackStripProps) {
  return (
    <div className="back-strip" data-testid="thread-back-strip">
      <button
        type="button"
        className="back-strip-main"
        data-testid="back-to-main-conversation"
        title={title || label}
        onClick={onBack}
      >
        <IconCornerUpLeft size={14} />
        <span className="back-strip-label">{label}</span>
      </button>
      <button
        type="button"
        className="back-strip-dismiss"
        data-testid="back-strip-dismiss"
        aria-label={dismissLabel}
        title={dismissLabel}
        onClick={onDismiss}
      >
        <IconClose size={14} />
      </button>
    </div>
  );
}
