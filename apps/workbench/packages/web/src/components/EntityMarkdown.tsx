import { createContext, useContext, useMemo, type KeyboardEvent, type ReactNode } from 'react';
import Markdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { t } from '../i18n';
import { MARKDOWN_REHYPE_PLUGINS, preserveNonHtmlTags } from '../markdown-html';
import { entityLinks, trimAutolinkJunk, type EntityLinkIndex } from '../markdown-links';
import { linkTarget } from '../paths';

export type EntityTarget =
  | { kind: 'task'; id: string }
  | { kind: 'todo'; id: string; goalId?: string }
  | { kind: 'goal'; id: string };

export const EntityJump = createContext<{ open: (target: EntityTarget) => void } | null>(null);
export const StewardThreadJump = createContext<{ open: (threadId: string) => void } | null>(null);
const LinkTabIndex = createContext<number | undefined>(undefined);

export const keepMarkdownUrl = (url: string) => url;

export function entityLinkLabel(kind: EntityTarget['kind']): string {
  if (kind === 'task') return t('entity.openTask');
  if (kind === 'todo') return t('entity.openTodo');
  return t('entity.openGoal');
}

function SharedEntityLink({
  href,
  title,
  children,
}: {
  href?: string;
  title?: string;
  children?: ReactNode;
}) {
  const entityJump = useContext(EntityJump);
  const threadJump = useContext(StewardThreadJump);
  const linkTabIndex = useContext(LinkTabIndex);
  const target = linkTarget(href ?? '');

  if (target.kind === 'web') {
    return (
      <a href={target.url} title={title} target="_blank" rel="noopener noreferrer" tabIndex={linkTabIndex}>
        {children}
      </a>
    );
  }
  if (target.kind === 'anchor') {
    return <a href={href} tabIndex={linkTabIndex}>{children}</a>;
  }
  if (target.kind === 'thread') {
    if (!threadJump) return <>{children}</>;
    const open = () => threadJump.open(target.id);
    return (
      <a
        className="thread-link entity-link"
        data-entity-kind="thread"
        data-entity-id={target.id}
        role="button"
        tabIndex={linkTabIndex ?? 0}
        title={title ?? t('view.openThread')}
        onClick={(e) => {
          e.preventDefault();
          e.currentTarget.focus({ preventScroll: true });
          open();
        }}
        onKeyDown={(e: KeyboardEvent) => {
          if (e.key !== 'Enter' && e.key !== ' ') return;
          e.preventDefault();
          open();
        }}
      >
        {children}
      </a>
    );
  }
  if (target.kind === 'task' || target.kind === 'todo' || target.kind === 'goal') {
    if (!entityJump) return <>{children}</>;
    const open = () => entityJump.open(target);
    return (
      <a
        className="entity-link"
        data-entity-kind={target.kind}
        data-entity-id={target.id}
        role="button"
        tabIndex={linkTabIndex ?? 0}
        title={title ?? entityLinkLabel(target.kind)}
        onClick={(e) => {
          e.preventDefault();
          e.currentTarget.focus({ preventScroll: true });
          open();
        }}
        onKeyDown={(e: KeyboardEvent) => {
          if (e.key !== 'Enter' && e.key !== ' ') return;
          e.preventDefault();
          open();
        }}
      >
        {children}
      </a>
    );
  }
  return <>{children}</>;
}

const SHARED_COMPONENTS = { a: SharedEntityLink };

/**
 * Shared Markdown renderer with the same URL allowlist/sanitization (`MARKDOWN_REHYPE_PLUGINS`,
 * `keepMarkdownUrl`, `trimAutolinkJunk`) and entity blue-link support (`task://`, `todo://`,
 * `goal://`, `thread://` + unique-match auto-linking) as `ThreadView`.
 */
export function EntityMarkdown({
  text,
  entityIndex,
  onOpenEntity,
  onOpenThread,
  className,
  linkTabIndex,
}: {
  text: string;
  entityIndex?: EntityLinkIndex | null;
  onOpenEntity?: (target: EntityTarget) => void;
  onOpenThread?: (threadId: string) => void;
  className?: string;
  linkTabIndex?: number;
}) {
  const inheritedEntity = useContext(EntityJump);
  const inheritedThread = useContext(StewardThreadJump);
  const entityValue = useMemo(
    () => (onOpenEntity ? { open: onOpenEntity } : inheritedEntity),
    [onOpenEntity, inheritedEntity],
  );
  const threadValue = useMemo(
    () => (onOpenThread ? { open: onOpenThread } : inheritedThread),
    [onOpenThread, inheritedThread],
  );
  const plugins = useMemo(
    () => [remarkGfm, trimAutolinkJunk, preserveNonHtmlTags, entityLinks(entityIndex ?? null)],
    [entityIndex],
  );

  const rendered = (
    <Markdown
      remarkPlugins={plugins}
      rehypePlugins={MARKDOWN_REHYPE_PLUGINS}
      components={SHARED_COMPONENTS}
      urlTransform={keepMarkdownUrl}
    >
      {text}
    </Markdown>
  );

  const body = (
    <LinkTabIndex.Provider value={linkTabIndex}>
      <StewardThreadJump.Provider value={threadValue}>
        <EntityJump.Provider value={entityValue}>{rendered}</EntityJump.Provider>
      </StewardThreadJump.Provider>
    </LinkTabIndex.Provider>
  );

  if (className) {
    return <div className={className}>{body}</div>;
  }
  return body;
}
