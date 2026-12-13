import type { ComponentProps, ReactNode } from 'react';
import { StewardConversation, useStewardDraft } from './StewardConversation';

/** Portfolio and Goal coordinators share the same chat viewport and composer. */
export function StewardPage({ initialDraft, unavailable, ...props }:
  Omit<ComponentProps<typeof StewardConversation>, 'editor'> & { initialDraft?: string; unavailable?: ReactNode }) {
  // The keyed page survives a directory outage. The sender must not.
  const editor = useStewardDraft(props.token, initialDraft);
  if (unavailable) return <article className="managed-goal-page">{unavailable}</article>;
  return <div className="steward-page is-chat">
    <StewardConversation {...props} editor={editor} />
  </div>;
}
