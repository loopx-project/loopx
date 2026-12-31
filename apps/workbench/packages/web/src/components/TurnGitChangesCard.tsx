import { useEffect, useState } from 'react';
import { ApiError, type Api, type GitDiff } from '../api';
import { t } from '../i18n';
import type { ManagerTurnChangedFile, ManagerTurnChanges, ManagerTurnWorktreeSummary } from '../loopx/manager';
import { IconChevron, IconFile, IconWorktree } from './icons';

export type OpenGitRequest = {
  worktree?: string | null;
  tab?: 'changes' | 'branch' | 'history';
};

function turnDiffError(error: unknown): string {
  const code = error instanceof ApiError ? error.details.gitCode : '';
  if (code === 'snapshot_unavailable') return t('git.errorSnapshotUnavailable');
  if (code === 'file_changed' || code === 'invalid_path' || code === 'unsupported_file') return t('git.errorFile');
  if (code === 'too_large') return t('git.errorLarge');
  if (code === 'timeout') return t('git.errorTimeout');
  return t('git.loadFailed');
}

function UnifiedDiffBody({ diff }: { diff: GitDiff }) {
  if (diff.binary) return <div className="turn-git-empty">{t('git.binary')}</div>;
  if (!diff.text) return <div className="turn-git-empty">{t('git.emptyDiff')}</div>;
  return <>
    {diff.truncated && <p className="turn-git-note">{t('git.truncated')}</p>}
    <pre className="git-diff turn-git-diff">
      {diff.text.split('\n').map((line, i) => (
        <span
          key={i}
          className={
            diff.untracked || (line.startsWith('+') && !line.startsWith('+++'))
              ? 'git-added'
              : line.startsWith('-') && !line.startsWith('---')
                ? 'git-removed'
                : line.startsWith('@@')
                  ? 'git-hunk'
                  : ''
          }
        >
          {line || ' '}
          {'\n'}
        </span>
      ))}
    </pre>
  </>;
}

function TurnFileRow({ api, goalId, summary, file }: {
  api?: Api;
  goalId: string;
  summary: ManagerTurnWorktreeSummary;
  file: ManagerTurnChangedFile;
}) {
  const [open, setOpen] = useState(false);
  const [loading, setLoading] = useState(false);
  const [diff, setDiff] = useState<GitDiff | null>(null);
  const [error, setError] = useState('');
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    if (!open || !api || diff) return;
    const ac = new AbortController();
    setLoading(true);
    setError('');
    api.gitDiff(
      { kind: 'goal', goalId },
      file.path,
      false,
      undefined,
      ac.signal,
      {
        worktree: summary.worktreeRel || undefined,
        from: summary.beforeRef,
        to: summary.afterRef,
      },
    ).then(
      value => { if (!ac.signal.aborted) { setDiff(value); setError(''); } },
      cause => { if (!ac.signal.aborted) setError(turnDiffError(cause)); },
    ).finally(() => {
      if (!ac.signal.aborted) setLoading(false);
    });
    return () => ac.abort();
  }, [open, api, goalId, file.path, summary.worktreeRel, summary.beforeRef, summary.afterRef, diff, attempt]);

  return <div className="changes-file">
    <button
      type="button"
      className="changes-row"
      aria-expanded={open}
      disabled={!api}
      title={file.path}
      onClick={() => setOpen(v => !v)}
    >
      <span className="changes-chevron"><IconChevron size={11} open={open} /></span>
      <IconFile size={14} />
      <span className="changes-path">{file.path}</span>
      <span className="diff-stats">
        {file.binary ? <span className="turn-git-bin">bin</span> : <>
          {file.added > 0 && <span className="diff-added">+{file.added}</span>}
          {file.removed > 0 && <span className="diff-removed">-{file.removed}</span>}
          {file.added === 0 && file.removed === 0 && <span className="turn-git-bin">{file.status}</span>}
        </>}
      </span>
    </button>
    {open && (
      <div className="turn-git-file-body">
        {loading && <div className="turn-git-empty" role="status">{t('common.loading')}</div>}
        {error && (
          <div className="turn-git-error" role="alert">
            <span>{error}</span>
            <button type="button" className="text-btn" onClick={() => setAttempt(n => n + 1)}>{t('common.retry')}</button>
          </div>
        )}
        {diff && <UnifiedDiffBody diff={diff} />}
      </div>
    )}
  </div>;
}

/** Compact per-turn Git/Worktree change card shown under finished managed loop replies. */
export function TurnGitChangesCard({ api, goalId, changes, onOpenGit }: {
  api?: Api;
  goalId: string;
  changes: ManagerTurnChanges;
  onOpenGit?: (opts?: OpenGitRequest) => void;
}) {
  const [open, setOpen] = useState(false);
  const allWorktrees: ManagerTurnWorktreeSummary[] = changes.otherWorktrees?.length
    ? [changes, ...changes.otherWorktrees]
    : [changes];
  const totalFiles = allWorktrees.reduce((sum, wt) => sum + wt.totalFiles, 0);
  const totalAdded = allWorktrees.reduce((sum, wt) => sum + wt.added, 0);
  const totalRemoved = allWorktrees.reduce((sum, wt) => sum + wt.removed, 0);
  const branchBadge = changes.branch || (changes.worktreeRel ? changes.worktreeRel : null);

  return <section className="changes turn-git-changes" data-turn-git-changes="true" aria-label={t('markdown.changed', totalFiles)}>
    <div className="turn-git-head-row">
      <button
        type="button"
        className="changes-head"
        aria-expanded={open}
        onClick={() => setOpen(v => !v)}
      >
        <span className="changes-chevron"><IconChevron size={12} open={open} /></span>
        <span className="turn-git-title">{t('markdown.changed', totalFiles)}</span>
        <span className="diff-stats">
          {totalAdded > 0 && <span className="diff-added">+{totalAdded}</span>}
          {totalRemoved > 0 && <span className="diff-removed">-{totalRemoved}</span>}
        </span>
        {branchBadge && <span className="turn-git-branch" title={branchBadge}>{branchBadge}</span>}
        {changes.otherWorktrees && changes.otherWorktrees.length > 0 && (
          <span className="turn-git-branch">{t('git.otherWorktrees', changes.otherWorktrees.length)}</span>
        )}
      </button>
      {onOpenGit && (
        <button
          type="button"
          className="icon-btn turn-git-open"
          aria-label={t('git.openInGit')}
          title={t('git.openInGit')}
          onClick={() => onOpenGit({ worktree: changes.worktreeRel || null, tab: 'branch' })}
        >
          <IconWorktree size={14} />
        </button>
      )}
    </div>
    {open && allWorktrees.map((wt, idx) => (
      <div key={`${wt.worktreeRel || 'main'}:${idx}`} className="turn-git-group">
        {allWorktrees.length > 1 && (
          <div className="turn-git-group-head">
            <span>{wt.branch ?? (wt.worktreeRel || t('git.mainWorktree'))}</span>
            {onOpenGit && (
              <button
                type="button"
                className="text-btn"
                onClick={() => onOpenGit({ worktree: wt.worktreeRel || null, tab: 'branch' })}
              >
                {t('git.openInGit')}
              </button>
            )}
          </div>
        )}
        {wt.files.map(file => (
          <TurnFileRow key={`${wt.worktreeRel}:${file.path}`} api={api} goalId={goalId} summary={wt} file={file} />
        ))}
      </div>
    ))}
  </section>;
}
