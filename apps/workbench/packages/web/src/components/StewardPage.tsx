import type { ComponentProps } from 'react';
import { StewardConversation } from './StewardConversation';

/** Portfolio and Goal coordinators share the same chat viewport and composer. */
export function StewardPage(props: ComponentProps<typeof StewardConversation>) {
  return <div className="steward-page is-chat">
    <StewardConversation {...props} />
  </div>;
}
