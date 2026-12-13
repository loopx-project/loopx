import { useState, type ComponentProps, type ReactNode } from 'react';
import { StewardConversation } from './StewardConversation';

/** Portfolio and Goal coordinators share the same chat viewport and composer. */
export function StewardPage({ initialDraft, unavailable, ...props }:
  Omit<ComponentProps<typeof StewardConversation>, 'draft' | 'setDraft'> & { initialDraft?: string; unavailable?: ReactNode }) {
  // The keyed page survives a directory outage. The sender must not.
  const [draft, setDraft] = useState(initialDraft ?? '');
  if (unavailable) return <article className="managed-goal-page">{unavailable}</article>;
  return <div className="steward-page is-chat">
    <StewardConversation {...props} draft={draft} setDraft={setDraft} />
  </div>;
}
