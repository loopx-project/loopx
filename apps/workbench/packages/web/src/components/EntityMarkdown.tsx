import { createContext, useContext, useEffect, useMemo, useRef, useState, type KeyboardEvent, type ReactNode } from 'react';
import Markdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { ApiError } from '../api';
import { copyText } from '../clipboard';
import { fileRef } from '../files';
import { t } from '../i18n';
import { MARKDOWN_REHYPE_PLUGINS, preserveNonHtmlTags } from '../markdown-html';
import { entityLinks, pathLinks, trimAutolinkJunk, type EntityLinkIndex } from '../markdown-links';
import { usePathLinks, type AskPaths } from '../path-presence';
import { findInlineFileRef, findPathRefs, uniquePaths } from '../path-refs';
import { HTML_FILE, IMAGE_FILE, linkTarget } from '../paths';

export type EntityTarget =
  | { kind: 'task'; id: string }
  | { kind: 'todo'; id: string; goalId?: string }
  | { kind: 'goal'; id: string };

export interface FileLinkHandlers {
  openText?: (path: string) => Promise<void>;
  openFile?: (path: string) => Promise<void>;
  openPreview?: (path: string) => void;
  /** Optional path-existence probe matching `ThreadView`'s `usePathLinks` source. */
  paths?: { scope: string; ask: AskPaths };
}

function askedPathsFor(text: string): string[] {
  const out = uniquePaths(findPathRefs(text), 24);
  if (out.length >= 24) return out;
  const withoutFences = text.replace(/```[\s\S]*?```|~~~[\s\S]*?~~~/g, '');
  for (const m of withoutFences.matchAll(/(?<!`)`([^`\n]+)`(?!`)/g)) {
    const ref = findInlineFileRef(m[1]!);
    if (ref && !out.includes(ref.path) && out.length < 24) out.push(ref.path);
  }
  return out;
}

export const EntityJump = createContext<{ open: (target: EntityTarget) => void } | null>(null);
export const StewardThreadJump = createContext<{ open: (threadId: string) => void } | null>(null);
export const FileLinkJump = createContext<FileLinkHandlers | null>(null);
const LinkTabIndex = createContext<number | undefined>(undefined);

export const keepMarkdownUrl = (url: string) => url;

export function entityLinkLabel(kind: EntityTarget['kind']): string {
  if (kind === 'task') return t('entity.openTask');
  if (kind === 'todo') return t('entity.openTodo');
  return t('entity.openGoal');
}

/**
 * Shared file-link click routing, tooltip, and copy-on-failure status note
 * for `FileLinkAnchor` and `FileTargetButton`. An explicit `onOpenFile` prop
 * overrides `FileLinkJump` context (matching `EntityMarkdown`).
 */
export function useFileLinkAction(path: string, onOpenFile?: (path: string) => Promise<void>) {
  const inherited = useContext(FileLinkJump);
  const fileJump = useMemo(
    () => (onOpenFile ? { openText: onOpenFile } : inherited),
    [onOpenFile, inherited],
  );
  const [note, setNote] = useState<string | null>(null);
  const mountedRef = useRef(true);
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);
  useEffect(() => {
    if (!note) return;
    const timer = setTimeout(() => {
      if (mountedRef.current) setNote(null);
    }, 3200);
    return () => clearTimeout(timer);
  }, [note]);

  const ref = fileRef(path);
  const picture = fileJump?.openFile !== undefined && IMAGE_FILE.test(ref.path);
  const htmlPreview = fileJump?.openPreview !== undefined && !ref.line && HTML_FILE.test(ref.path);
  const copy = async () => {
    const copied = await copyText(path);
    if (mountedRef.current) setNote(copied ? t('view.pathCopied') : t('view.copyFailedSelect'));
  };
  const failed = async (error: unknown) => {
    const copied = await copyText(path);
    if (!mountedRef.current) return;
    if (error instanceof ApiError && error.status === 404) setNote(copied ? t('view.missingCopied') : t('view.missing'));
    else setNote(copied ? t('view.noPreviewCopied') : t('view.noPreview'));
  };
  const act = () => {
    if (picture) {
      try {
        void fileJump.openFile!(ref.path).catch(failed);
      } catch (error) {
        void failed(error);
      }
    } else if (htmlPreview) {
      fileJump.openPreview!(ref.path);
    } else if (fileJump?.openText) {
      try {
        void fileJump.openText(path).catch(failed);
      } catch (error) {
        void failed(error);
      }
    } else {
      void copy();
    }
  };
  const defaultTitle = picture
    ? t('view.viewImage', path)
    : htmlPreview
      ? t('view.previewPage')
      : fileJump?.openText
        ? t('view.openFile', path)
        : t('view.copyPath', path);

  return { note, act, defaultTitle };
}

function FileLinkAnchor({
  path,
  title,
  children,
}: {
  path: string;
  title?: string;
  children?: ReactNode;
}) {
  const linkTabIndex = useContext(LinkTabIndex);
  const { note, act, defaultTitle } = useFileLinkAction(path);
  return (
    <a
      className="file-link"
      role="button"
      tabIndex={linkTabIndex ?? 0}
      title={title ?? defaultTitle}
      onClick={(e) => {
        e.preventDefault();
        e.currentTarget.focus({ preventScroll: true });
        act();
      }}
      onKeyDown={(e: KeyboardEvent) => {
        if (e.key !== 'Enter' && e.key !== ' ') return;
        e.preventDefault();
        act();
      }}
    >
      {children}
      {note && (
        <span className="file-link-note" role="status">
          {note}
        </span>
      )}
    </a>
  );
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
  if (target.kind === 'file') {
    return (
      <FileLinkAnchor path={target.path} title={title}>
        {children}
      </FileLinkAnchor>
    );
  }
  return <>{children}</>;
}

const SHARED_COMPONENTS = { a: SharedEntityLink };

/**
 * Shared Markdown renderer with the same URL allowlist/sanitization (`MARKDOWN_REHYPE_PLUGINS`,
 * `keepMarkdownUrl`, `trimAutolinkJunk`), entity blue-link support (`task://`, `todo://`,
 * `goal://`, `thread://` + unique-match auto-linking), and clickable file links as `ThreadView`.
 */
export function EntityMarkdown({
  text,
  done = true,
  entityIndex,
  onOpenEntity,
  onOpenThread,
  onOpenFile,
  className,
  linkTabIndex,
}: {
  text: string;
  done?: boolean;
  entityIndex?: EntityLinkIndex | null;
  onOpenEntity?: (target: EntityTarget) => void;
  onOpenThread?: (threadId: string) => void;
  onOpenFile?: (path: string) => Promise<void>;
  className?: string;
  linkTabIndex?: number;
}) {
  const inheritedEntity = useContext(EntityJump);
  const inheritedThread = useContext(StewardThreadJump);
  const inheritedFile = useContext(FileLinkJump);
  const entityValue = useMemo(
    () => (onOpenEntity ? { open: onOpenEntity } : inheritedEntity),
    [onOpenEntity, inheritedEntity],
  );
  const threadValue = useMemo(
    () => (onOpenThread ? { open: onOpenThread } : inheritedThread),
    [onOpenThread, inheritedThread],
  );
  const fileValue = useMemo(
    () => (onOpenFile ? { openText: onOpenFile } : inheritedFile),
    [onOpenFile, inheritedFile],
  );
  const pathSource = fileValue?.paths;
  const asked = useMemo(() => (done && pathSource ? askedPathsFor(text) : []), [done, pathSource, text]);
  const { linkable, key } = usePathLinks(pathSource?.scope, asked, pathSource?.ask, done);
  const plugins = useMemo(() => {
    const base = [remarkGfm, trimAutolinkJunk, preserveNonHtmlTags];
    return key
      ? [...base, pathLinks(linkable), entityLinks(entityIndex ?? null)]
      : [...base, entityLinks(entityIndex ?? null)];
  }, [entityIndex, linkable, key]);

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
      <FileLinkJump.Provider value={fileValue}>
        <StewardThreadJump.Provider value={threadValue}>
          <EntityJump.Provider value={entityValue}>{rendered}</EntityJump.Provider>
        </StewardThreadJump.Provider>
      </FileLinkJump.Provider>
    </LinkTabIndex.Provider>
  );

  if (className) {
    return <div className={className}>{body}</div>;
  }
  return body;
}
