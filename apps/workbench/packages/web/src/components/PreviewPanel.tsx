import { useCallback, useEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import type { Api, TextFile } from '../api';
import { PREVIEWABLE_FILE } from '../paths';
import { IconBack, IconClose, IconExternal, IconRefresh } from './icons';
import { DockPanel } from './DockPanel';
import { externalPreview, isApprovedExternalPreview, isCspEmbeddablePreviewUrl, isLoopbackPreviewOrigin } from '../preview-notes';
import { PreviewAnnotations } from './PreviewAnnotations';
import { t } from '../i18n';

/**
 * A page an agent wrote, rendered: the file is served from the thread's directory through a
 * short-lived signed URL, and the iframe is sandboxed to scripts only — the page cannot reach the
 * hub's storage or API, open popups, or navigate away. Refresh re-signs and reloads, so it always
 * shows what is on disk right now. Nothing else reloads it: events streaming into the thread
 * re-render the parent, and that must not disturb the page the person is reading.
 */

interface Props {
  api: Api;
  threadId: string;
  path: string;
  onClose: () => void;
  /** On a computer it goes in the side column beside the conversation instead of over it. */
  docked?: boolean;
  /** Opened from a list: the way back to it, in place of just closing. */
  onBack?: () => void;
  /** Switch directly to the syntax-highlighted source view in FilesPanel. */
  onViewSource?: () => void;
  /** True when the current session is a read-only share link (disables annotation mutations). */
  readOnly?: boolean;
}

export function PreviewPanel({ api, threadId, path, onClose, docked = false, onBack, onViewSource, readOnly = false }: Props) {
  const frame = useRef<HTMLIFrameElement>(null);
  const [error, setError] = useState<string | null>(null);
  const [url, setUrl] = useState<string | null>(null);
  const [blockedExternalUrl, setBlockedExternalUrl] = useState<string | null>(null);
  const [refreshedAt, setRefreshedAt] = useState(0);
  const [mode, setMode] = useState<'preview' | 'source'>('preview');
  const [sourceFile, setSourceFile] = useState<TextFile | null>(null);
  const [sourceLoading, setSourceLoading] = useState(false);
  const [sourceError, setSourceError] = useState<string | null>(null);
  const alive = useRef(true);
  const isExternalPath = /^https?:\/\//i.test(path);
  const canToggleSource = !isExternalPath && PREVIEWABLE_FILE.test(path);

  const load = useCallback(async () => {
    setError(null);
    setBlockedExternalUrl(null);
    try {
      const appOrigin = typeof window !== 'undefined' ? window.location.origin : '';
      const ext = externalPreview(path, appOrigin);
      if (ext) {
        let approved = isLoopbackPreviewOrigin(ext);
        if (!approved) {
          const policy = typeof api.previewPolicy === 'function'
            ? await api.previewPolicy().catch(() => null)
            : null;
          approved = isApprovedExternalPreview(ext, appOrigin, policy);
        }
        if (!alive.current) return;
        if (!approved) {
          setUrl(null);
          setBlockedExternalUrl(ext);
          setError(t('preview.blockedOrigin', new URL(ext).origin));
          return;
        }
        setUrl(ext);
        setRefreshedAt(Date.now());
        return;
      }
      const signed = (await api.previewLink(threadId, path)).url;
      if (!alive.current) return;
      if (!isCspEmbeddablePreviewUrl(signed)) {
        let origin = signed;
        try {
          origin = new URL(signed).origin;
        } catch {
          // keep raw signed URL as fallback label
        }
        setUrl(null);
        setBlockedExternalUrl(signed);
        setError(t('preview.blockedOrigin', origin));
        return;
      }
      setUrl(signed);
      setRefreshedAt(Date.now());
    } catch (e) {
      if (alive.current) {
        setUrl(null);
        setError(e instanceof Error ? e.message : String(e));
      }
    }
  }, [api, threadId, path]);

  const loadSource = useCallback(async () => {
    setSourceLoading(true);
    setSourceError(null);
    try {
      const file = await api.threadText(threadId, path);
      if (!alive.current) return;
      setSourceFile(file);
    } catch (e) {
      if (alive.current) setSourceError(e instanceof Error ? e.message : String(e));
    } finally {
      if (alive.current) setSourceLoading(false);
    }
  }, [api, threadId, path]);

  useEffect(() => {
    alive.current = true;
    setMode('preview');
    setSourceFile(null);
    setSourceError(null);
    void load();
    return () => {
      alive.current = false;
    };
  }, [load]);

  const switchToSource = () => {
    if (onViewSource) {
      onViewSource();
      return;
    }
    setMode('source');
    if (!sourceFile && !sourceLoading) void loadSource();
  };

  const name = path.split('/').pop() || path;

  const bar = (
    <div className="preview-bar">
      {onBack && <button className="ghost" onClick={onBack} aria-label={t('common.back')}><IconBack size={14} /></button>}
      <span className="preview-name" title={path}>
        {name}
      </span>
      <span className="preview-actions">
        {canToggleSource && (
          <div className="files-seg preview-mode-seg" role="group" aria-label={t('view.display')} data-testid="preview-mode-toggle">
            <button
              type="button"
              className={mode === 'preview' ? 'on' : ''}
              aria-pressed={mode === 'preview'}
              data-testid="preview-mode-render"
              onClick={() => setMode('preview')}
            >
              {t('files.preview')}
            </button>
            <button
              type="button"
              className={mode === 'source' ? 'on' : ''}
              aria-pressed={mode === 'source'}
              data-testid="preview-mode-source"
              onClick={switchToSource}
            >
              {t('files.source')}
            </button>
          </div>
        )}
        <button className="ghost" onClick={() => void (mode === 'source' ? loadSource() : load())}>
          <IconRefresh size={14} /> {t('preview.refresh')}
        </button>
        {mode === 'preview' && (
          <button
            className="ghost"
            onClick={() => {
              const target = url ?? blockedExternalUrl;
              if (target) window.open(target, '_blank', 'noopener,noreferrer');
            }}
          >
            <IconExternal size={14} /> {t('preview.newTab')}
          </button>
        )}
        <button className="ghost" onClick={onClose} aria-label={t('preview.close')}>
          <IconClose size={14} />
        </button>
      </span>
    </div>
  );
  const body = mode === 'source' ? (
    <div className="preview-source" data-testid="preview-source-view">
      {sourceError && <p className="panel-error" role="alert">{sourceError} <button className="text-btn" onClick={() => void loadSource()}>{t('common.retry')}</button></p>}
      {sourceLoading && !sourceFile ? (
        <div className="preview-loading" role="status">{t('common.loading')}</div>
      ) : sourceFile?.text !== null && sourceFile ? (
        <pre className="preview-source-code"><code>{sourceFile.text}</code></pre>
      ) : !sourceError ? (
        <div className="preview-loading" role="status">{t('files.notFound')}</div>
      ) : null}
    </div>
  ) : <>
    {error && (
      <p className="panel-error" role="alert">
        {error}{' '}
        {blockedExternalUrl ? (
          <button className="text-btn" onClick={() => window.open(blockedExternalUrl, '_blank', 'noopener,noreferrer')}>
            {t('preview.newTab')}
          </button>
        ) : (
          <button className="text-btn" onClick={() => void load()}>{t('common.retry')}</button>
        )}
      </p>
    )}
    {url ? (
      <iframe
        ref={frame}
        key={`${url}#${refreshedAt}`}
        className="preview-frame"
        src={url}
        // On the preview port the page has an origin of its own, apart from the app: scripts
        // run, its own assets load same-origin, and the app stays out of reach. Without
        // allow-same-origin the frame would be opaque and the browser would block its CSS.
        sandbox="allow-scripts allow-same-origin"
        title={t('preview.label', name)}
      />
    ) : !error ? <div className="preview-loading" role="status">{t('preview.opening')}</div> : null}
    <PreviewAnnotations
      api={api}
      threadId={threadId}
      path={path}
      url={url}
      frame={frame}
      generation={refreshedAt}
      unavailable={Boolean(error)}
      readOnly={readOnly}
    />
  </>;
  if (docked) return <DockPanel label={t('preview.label', name)} onDismiss={onBack ?? onClose}><div className="preview docked">{bar}{body}</div></DockPanel>;
  return createPortal(
    <div className="preview-scrim" onClick={onClose}>
      <div className="preview" role="dialog" aria-modal="true" aria-label={t('preview.label', name)} onClick={(e) => e.stopPropagation()}>
        {bar}
        {body}
      </div>
    </div>, document.body
  );
}
