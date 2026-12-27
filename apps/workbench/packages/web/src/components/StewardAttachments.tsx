import React, { useCallback, useLayoutEffect, useRef, useState } from 'react';
import { t } from '../i18n';
import { sizeLabel } from '../files';
import { downloadBlob, prepareImage, type PreparedImage } from '../images';
import {
  MAX_STEWARD_IMAGES, MAX_STEWARD_IMAGE_TOTAL_BYTES, MAX_STEWARD_UPLOADS, MAX_STEWARD_UPLOAD_BYTES,
  proxyPathOfCorePath, uploadStewardFile, type ChatUpload,
} from '../loopx/manager';
import { IconClose, IconFile, IconRefresh } from './icons';
import { Lightbox } from './Lightbox';

type PendingUpload = {
  key: number;
  file: File;
  status: 'pending' | 'uploading' | 'ready' | 'error';
  session?: string;
  upload?: ChatUpload;
};
export type ComposerAttachments = { images: PreparedImage[]; uploads: PendingUpload[] };

type Transfer = {
  session: string;
  controller: AbortController;
  result: Promise<ChatUpload | null>;
};

/** The draft survives a hidden sender. A transfer and its receipt belong to one session only. */
export function useStewardAttachments(token: string | undefined) {
  const [images, setImages] = useState<PreparedImage[]>([]);
  const [uploads, setUploads] = useState<PendingUpload[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [preparing, setPreparing] = useState(false);
  const seq = useRef(0);
  const generation = useRef(0);
  const pendingImages = useRef(0);
  const transfers = useRef(new Map<number, Transfer>());
  const draft = useRef<ComposerAttachments>({ images, uploads });

  function replaceImages(next: PreparedImage[]) {
    for (const image of draft.current.images) {
      if (!next.includes(image)) URL.revokeObjectURL(image.previewUrl);
    }
    draft.current.images = next;
    setImages(next);
  }

  const replaceUploads = useCallback((next: PendingUpload[]) => {
    draft.current.uploads = next;
    setUploads(next);
  }, []);

  useLayoutEffect(() => {
    setImages(draft.current.images);
    setUploads(draft.current.uploads);
    setError(null);
    setPreparing(false);
    return () => {
      generation.current++;
      pendingImages.current = 0;
      for (const transfer of transfers.current.values()) transfer.controller.abort();
      transfers.current.clear();
      for (const image of draft.current.images) URL.revokeObjectURL(image.previewUrl);
      draft.current = { images: [], uploads: [] };
    };
  }, [token]);

  async function addImages(files: File[]) {
    if (!files.length) return;
    if (files.length + draft.current.images.length + pendingImages.current > MAX_STEWARD_IMAGES) {
      setError(t('loopx.stewardMaxImages', MAX_STEWARD_IMAGES));
      return;
    }
    setError(null);
    const owner = generation.current;
    pendingImages.current += files.length;
    setPreparing(true);
    const results = await Promise.allSettled(files.map(prepareImage));
    const prepared = results.flatMap(result => result.status === 'fulfilled' ? [result.value] : []);
    const failed = results.find(result => result.status === 'rejected');
    if (generation.current === owner) {
      pendingImages.current -= files.length;
      setPreparing(pendingImages.current > 0);
      const next = [...draft.current.images, ...prepared];
      const size = next.reduce((sum, { data }) => {
        const padding = data.endsWith('==') ? 2 : data.endsWith('=') ? 1 : 0;
        return sum + data.length * 3 / 4 - padding;
      }, 0);
      if (failed) setError(failed.reason instanceof Error ? failed.reason.message : t('images.unreadable'));
      else if (size > MAX_STEWARD_IMAGE_TOTAL_BYTES) setError(t('loopx.stewardImagesTooLarge'));
      else return replaceImages(next);
    }
    for (const image of prepared) URL.revokeObjectURL(image.previewUrl);
  }

  // First send may open the session at the same time as the uploader binds to it.
  const upload = useCallback((item: PendingUpload, session: string): Promise<ChatUpload | null> => {
    const row = draft.current.uploads.find(file => file.key === item.key);
    if (!row) return Promise.resolve(null);
    if (row.session === session && row.upload) return Promise.resolve(row.upload);
    const active = transfers.current.get(row.key);
    if (active?.session === session) return active.result;
    active?.controller.abort();
    const controller = new AbortController();
    const patch = (status: PendingUpload['status'], receipt?: ChatUpload) => {
      replaceUploads(draft.current.uploads.map(file =>
        file.key === row.key ? { ...row, status, session, upload: receipt } : file));
    };
    patch('uploading');
    const result = uploadStewardFile(token, session, row.file, controller.signal).then(receipt => {
      if (controller.signal.aborted) return null;
      patch('ready', receipt);
      return receipt;
    }, () => {
      if (!controller.signal.aborted) patch('error');
      return null;
    }).finally(() => {
      if (transfers.current.get(row.key)?.controller === controller) transfers.current.delete(row.key);
    });
    transfers.current.set(row.key, { controller, session, result });
    return result;
  }, [replaceUploads, token]);

  const bind = useCallback((session: string | null) => {
    if (!session) return;
    for (const row of draft.current.uploads) {
      if (row.session !== session || row.status === 'pending') void upload(row, session);
    }
    return () => {
      for (const [key, transfer] of transfers.current) {
        if (transfer.session !== session) continue;
        transfer.controller.abort();
        transfers.current.delete(key);
      }
      if (draft.current.uploads.some(row => row.status === 'uploading' && row.session === session)) {
        replaceUploads(draft.current.uploads.map(row => row.status === 'uploading' && row.session === session
          ? { key: row.key, file: row.file, status: 'pending' } : row));
      }
    };
  }, [replaceUploads, upload]);

  function addFiles(files: File[], session: string | null) {
    if (!files.length) return;
    if (files.length + draft.current.uploads.length > MAX_STEWARD_UPLOADS) {
      setError(t('loopx.stewardMaxFiles', MAX_STEWARD_UPLOADS));
      return;
    }
    setError(null);
    const accepted: PendingUpload[] = [];
    for (const file of files) {
      if (!file.size) setError(t('uploads.empty', file.name));
      else if (file.size > MAX_STEWARD_UPLOAD_BYTES) setError(t('loopx.stewardFileTooLarge', file.name));
      else accepted.push({ key: ++seq.current, file, status: 'pending' });
    }
    replaceUploads([...draft.current.uploads, ...accepted]);
    if (session) for (const row of accepted) void upload(row, session);
  }

  function addPreparedImages(incoming: PreparedImage[]): { accepted: PreparedImage[]; droppedCount: number; rejectedUrls: string[]; overBudget: boolean } {
    const existingIds = new Set(draft.current.images.map(img => img.id));
    const fresh = incoming.filter(img => !existingIds.has(img.id));
    if (!fresh.length) return { accepted: [], droppedCount: 0, rejectedUrls: [], overBudget: false };
    const room = Math.max(0, MAX_STEWARD_IMAGES - draft.current.images.length - pendingImages.current);
    const accepted = fresh.slice(0, room);
    const dropped = fresh.slice(room);
    const next = [...draft.current.images, ...accepted];
    const size = next.reduce((sum, { data }) => {
      const padding = data.endsWith('==') ? 2 : data.endsWith('=') ? 1 : 0;
      return sum + data.length * 3 / 4 - padding;
    }, 0);
    if (size > MAX_STEWARD_IMAGE_TOTAL_BYTES) {
      setError(t('loopx.stewardImagesTooLarge'));
      return { accepted: [], droppedCount: fresh.length, rejectedUrls: fresh.map(img => img.previewUrl), overBudget: true };
    }
    if (dropped.length > 0) setError(t('loopx.stewardMaxImages', MAX_STEWARD_IMAGES));
    else setError(null);
    if (accepted.length) replaceImages(next);
    return { accepted, droppedCount: dropped.length, rejectedUrls: dropped.map(img => img.previewUrl), overBudget: false };
  }

  function remove(sent: ComposerAttachments) {
    const keys = new Set(sent.uploads.map(row => row.key));
    for (const key of keys) {
      transfers.current.get(key)?.controller.abort();
      transfers.current.delete(key);
    }
    replaceUploads(draft.current.uploads.filter(row => !keys.has(row.key)));
    replaceImages(draft.current.images.filter(image => !sent.images.includes(image)));
    setError(null);
  }

  return { images, uploads, error, preparing, addImages, addPreparedImages, addFiles, upload, bind, remove,
    blocked: preparing || uploads.some(row => row.status === 'uploading' || row.status === 'error'),
    snapshot: () => ({ ...draft.current }) };
}


export function ImageStrip({ images, onRemove }: {
  images: { name: string; url: string }[];
  onRemove?: (index: number) => void;
}) {
  const [preview, setPreview] = useState<number | null>(null);
  if (!images.length) return null;
  return <div className={`steward-image-strip${onRemove ? ' is-draft' : ' is-history'}`}>
    {images.map((image, index) => <div className="steward-image-thumb" key={`${image.name}-${index}`}>
      <button type="button" className="steward-image-view" aria-label={t('preview.label', image.name)}
        onClick={() => setPreview(index)}>
        <img src={image.url} alt={image.name} />
      </button>
      {onRemove ? <button type="button" className="steward-image-remove"
        aria-label={t('composer.remove', image.name)} onClick={() => onRemove(index)}>
        <IconClose size={12} />
      </button> : null}
    </div>)}
    {preview !== null ? <Lightbox images={images.map(image => ({ name: image.name, url: image.url }))}
      initialIndex={preview} onClose={() => setPreview(null)} /> : null}
  </div>;
}

export function HistoryUploadChip({ upload, token }: { upload: ChatUpload; token: string | undefined }) {
  const [downloading, setDownloading] = useState(false);
  const [failed, setFailed] = useState(false);
  const download = async () => {
    if (downloading) return;
    setDownloading(true);
    setFailed(false);
    try {
      const response = await fetch(proxyPathOfCorePath(upload.download_url), {
        headers: { Authorization: `Bearer ${token ?? ''}` },
      });
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      downloadBlob(await response.blob(), upload.name);
    } catch {
      setFailed(true);
    } finally {
      setDownloading(false);
    }
  };
  return <button type="button" className={`steward-file-chip is-download${failed ? ' has-error' : ''}`}
    onClick={() => void download()} disabled={downloading}
    title={failed ? t('loopx.stewardDownloadFailed') : upload.name}
    aria-label={failed ? t('loopx.stewardDownloadFailed') : t('uploads.download', upload.name)}>
    <IconFile size={16} />
    <span className="steward-file-name">{upload.name}</span>
    <span className="steward-file-size">{failed ? t('loopx.stewardDownloadFailed') : downloading ? t('uploads.loading') : sizeLabel(upload.size)}</span>
  </button>;
}

export function AttachmentDraft({ files, session, onRemoveImage }: {
  files: ReturnType<typeof useStewardAttachments>;
  session: string | null;
  onRemoveImage?: (image: PreparedImage) => void;
}) {
  const { images, uploads, error, remove, upload } = files;
  return <>
    {error ? <p className="steward-attach-error" role="alert">{error}</p> : null}
    {images.length ? <ImageStrip images={images.map(image => ({
      name: image.name, url: image.previewUrl,
    }))} onRemove={index => {
      const target = images[index];
      if (!target) return;
      if (onRemoveImage) onRemoveImage(target);
      else remove({ images: [target], uploads: [] });
    }} /> : null}
    {uploads.length ? <div className="steward-file-chips" aria-label={t('composer.attachments')}>
      {uploads.map(row => {
        const name = row.file.name || 'upload.bin';
        return <div className={`steward-file-chip is-draft status-${row.status}`} key={row.key}>
          <IconFile size={16} />
          <span className="steward-file-name" title={name}>{name}</span>
          <span className="steward-file-size">{sizeLabel(row.file.size)}</span>
          {row.status === 'uploading'
            ? <span className="steward-file-status">{t('loopx.stewardUploading')}</span> : null}
          {row.status === 'error' ? <>
            <span className="steward-file-status is-error" role="alert">{t('loopx.stewardUploadFailed')}</span>
            <button type="button" className="steward-file-retry" aria-label={t('loopx.stewardUploadRetry', name)}
              title={t('loopx.stewardUploadRetry', name)} disabled={!session} onClick={() => session && void upload(row, session)}><IconRefresh size={14} /></button>
          </> : null}
          <button type="button" className="steward-file-remove" aria-label={t('loopx.stewardRemoveUpload', name)}
            onClick={() => remove({ images: [], uploads: [row] })}><IconClose size={12} /></button>
        </div>;
      })}
    </div> : null}
  </>;
}
