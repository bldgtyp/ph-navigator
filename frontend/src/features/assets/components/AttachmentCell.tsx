import { useMemo, useRef, useState, type DragEvent } from "react";
import { createPortal } from "react-dom";
import { AlertTriangle, Loader2, Paperclip, Plus } from "lucide-react";
import { assetDownloadMessage } from "../api";
import { uploadAsset, useAssetDownload, useAssetUrls } from "../hooks";
import { sameAttachmentAssetIds } from "../lib";
import type { AssetUrls, AttachmentFieldConfig } from "../types";

type AttachmentCellProps = {
  projectId: string;
  value: string[];
  config: AttachmentFieldConfig;
  readOnly: boolean;
  onChange: (next: string[]) => Promise<void> | void;
  showInlineEmptyButton?: boolean;
  /** "cell" = compact tiles for dense tables; "card" = roomier tiles for
   * spec-card / expansion surfaces where there is vertical room. */
  variant?: "cell" | "card";
} & (
  | { assetUrlById?: undefined; assetUrlsPending?: never }
  | { assetUrlById: ReadonlyMap<string, AssetUrls>; assetUrlsPending: boolean }
);

export function AttachmentCell({
  projectId,
  value,
  config,
  readOnly,
  onChange,
  assetUrlById,
  assetUrlsPending: externalAssetUrlsPending = false,
  showInlineEmptyButton = false,
  variant = "cell",
}: AttachmentCellProps) {
  const inputRef = useRef<HTMLInputElement | null>(null);
  const [modalIndex, setModalIndex] = useState<number | null>(null);
  const [pending, setPending] = useState<string[]>([]);
  const [failed, setFailed] = useState<string[]>([]);
  const [dragActive, setDragActive] = useState(false);
  // Enter/leave fire per descendant during a drag; a depth counter keeps the
  // highlight steady instead of flickering as the cursor crosses children.
  const dragDepth = useRef(0);
  const urls = useAssetUrls(projectId, assetUrlById ? [] : value);
  const assetUrlsPending = assetUrlById ? externalAssetUrlsPending : urls.isPending;
  const urlById = useMemo(
    () => assetUrlById ?? new Map((urls.data ?? []).map((item) => [item.asset_id, item])),
    [assetUrlById, urls.data],
  );

  const accept = useMemo(() => {
    const accepted = new Set(config.allowedTypes);
    if (accepted.has("image/heic")) accepted.add(".heic");
    if (accepted.has("image/heif")) accepted.add(".heif");
    return Array.from(accepted).join(",");
  }, [config.allowedTypes]);
  const commitChange = async (next: string[]) => {
    if (!sameAttachmentAssetIds(value, next)) await onChange(next);
  };
  const attachFiles = async (files: FileList | File[]) => {
    if (readOnly) return;
    const accepted = Array.from(files).filter((file) => {
      if (!config.allowedTypes.includes(file.type || "application/octet-stream")) {
        const name = file.name.toLowerCase();
        if (
          (name.endsWith(".heic") || name.endsWith(".heif")) &&
          (config.allowedTypes.includes("image/heic") || config.allowedTypes.includes("image/heif"))
        ) {
          return true;
        }
        return name.endsWith(".hbjson") && config.allowedTypes.includes("application/json");
      }
      return true;
    });
    const next = [...value];
    const failures: string[] = [];
    setPending(accepted.map((file) => file.name));
    try {
      for (const file of accepted) {
        if (next.length >= config.maxCount) break;
        try {
          const assetId = await uploadAsset(projectId, config.assetKind, file);
          if (!next.includes(assetId)) next.push(assetId);
        } catch {
          failures.push(file.name);
        }
      }
      await commitChange(next);
    } finally {
      setPending([]);
      if (failures.length) setFailed((prev) => [...prev, ...failures]);
    }
  };

  const dismissFailed = (name: string) =>
    setFailed((prev) => prev.filter((failedName) => failedName !== name));

  const detachAt = async (targetIndex: number) => {
    if (readOnly || value.length === 0) return;
    const next = value.filter((_, index) => index !== targetIndex);
    await commitChange(next);
    // Keep the preview modal on a sensible neighbour, or close it if the
    // strip is now empty.
    const nextIndex = Math.max(0, Math.min(targetIndex, next.length - 1));
    setModalIndex(next[nextIndex] ? nextIndex : null);
  };

  const replaceSelected = async (files: FileList | null) => {
    const file = files?.[0];
    if (!file || readOnly || modalIndex === null) return;
    const assetId = await uploadAsset(projectId, config.assetKind, file);
    const next = value.map((existing, index) => (index === modalIndex ? assetId : existing));
    await commitChange(next);
  };

  const resetDrag = () => {
    dragDepth.current = 0;
    setDragActive(false);
  };
  const onDragEnter = (event: DragEvent<HTMLDivElement>) => {
    if (readOnly) return;
    event.preventDefault();
    dragDepth.current += 1;
    setDragActive(true);
  };
  const onDragLeave = () => {
    if (readOnly) return;
    dragDepth.current -= 1;
    if (dragDepth.current <= 0) resetDrag();
  };
  const onDrop = (event: DragEvent<HTMLDivElement>) => {
    event.preventDefault();
    resetDrag();
    void attachFiles(event.dataTransfer.files);
  };
  const isEmpty = value.length === 0 && pending.length === 0 && failed.length === 0;
  const shouldRenderEmptyDropButton = isEmpty && !readOnly;

  return (
    <div
      className={`attachment-cell attachment-cell--${variant} ${
        showInlineEmptyButton ? "attachment-cell-inline" : ""
      } ${dragActive && !readOnly ? "drag-active" : ""}`}
      onDragEnter={onDragEnter}
      onDragOver={(event) => {
        if (!readOnly) event.preventDefault();
      }}
      onDragLeave={onDragLeave}
      onDrop={onDrop}
    >
      <input
        ref={inputRef}
        className="attachment-file-input"
        type="file"
        multiple
        accept={accept}
        onChange={(event) => void attachFiles(event.target.files ?? [])}
      />
      {shouldRenderEmptyDropButton ? (
        <button
          type="button"
          className="attachment-drop-button"
          onClick={() => inputRef.current?.click()}
        >
          <Paperclip size={16} aria-hidden="true" />
          <span>Drop files here</span>
        </button>
      ) : isEmpty ? null : (
        <div className="attachment-strip">
          {value.map((assetId, index) => {
            const asset = urlById.get(assetId);
            if (assetUrlsPending) {
              return (
                <AttachmentPendingTile key={`${assetId}-${index}`} label="Loading attachment" />
              );
            }
            const unavailable = !asset;
            return (
              <button
                type="button"
                key={`${assetId}-${index}`}
                className={`attachment-thumb${unavailable ? " attachment-unavailable" : ""}`}
                title={
                  asset
                    ? `${asset.original_filename} · ${asset.content_type}`
                    : assetDownloadMessage("asset_not_found")
                }
                aria-label={unavailable ? "Unavailable attachment" : undefined}
                onClick={() => setModalIndex(index)}
              >
                {unavailable ? (
                  <AlertTriangle size={16} aria-hidden="true" />
                ) : asset.thumbnail_url ? (
                  <img src={asset.thumbnail_url} alt="" />
                ) : (
                  <span
                    className="attachment-doc-thumb"
                    data-kind={fileGlyph(asset.content_type).toLowerCase()}
                  >
                    <span>{fileGlyph(asset.content_type)}</span>
                  </span>
                )}
              </button>
            );
          })}
          {pending.map((name) => (
            <AttachmentPendingTile key={name} label={`Uploading ${name}`} />
          ))}
          {failed.map((name) => (
            <button
              type="button"
              className="attachment-error-tile"
              key={`failed-${name}`}
              title={`Upload failed: ${name} — click to dismiss`}
              aria-label={`Upload failed: ${name}`}
              onClick={() => dismissFailed(name)}
            >
              <AlertTriangle size={16} aria-hidden="true" />
            </button>
          ))}
          {!readOnly && value.length + pending.length < config.maxCount ? (
            <button
              type="button"
              className="attachment-add-tile"
              title="Add file"
              aria-label="Add file"
              onClick={() => inputRef.current?.click()}
            >
              <Plus size={16} aria-hidden="true" />
            </button>
          ) : null}
        </div>
      )}
      {modalIndex !== null && value[modalIndex]
        ? createPortal(
            <AttachmentModal
              key={value[modalIndex]}
              projectId={projectId}
              assetId={value[modalIndex]}
              asset={urlById.get(value[modalIndex])}
              readOnly={readOnly}
              onClose={() => setModalIndex(null)}
              onPrev={() => setModalIndex((current) => Math.max(0, (current ?? 0) - 1))}
              onNext={() =>
                setModalIndex((current) => Math.min(value.length - 1, (current ?? 0) + 1))
              }
              onDetach={() => void detachAt(modalIndex)}
              onReplace={replaceSelected}
            />,
            document.body,
          )
        : null}
    </div>
  );
}

function AttachmentPendingTile({ label }: { label: string }) {
  return (
    <span className="attachment-pending" title={`${label}…`} aria-label={label} role="status">
      <Loader2 className="attachment-spinner" size={16} aria-hidden="true" />
    </span>
  );
}

function AttachmentModal({
  projectId,
  assetId,
  asset,
  readOnly,
  onClose,
  onPrev,
  onNext,
  onDetach,
  onReplace,
}: {
  projectId: string;
  assetId: string;
  asset: AssetUrls | undefined;
  readOnly: boolean;
  onClose: () => void;
  onPrev: () => void;
  onNext: () => void;
  onDetach: () => void;
  onReplace: (files: FileList | null) => void;
}) {
  const replaceRef = useRef<HTMLInputElement | null>(null);
  const { download, downloadError } = useAssetDownload();
  const isImage = asset?.content_type.startsWith("image/");
  const unavailable = !asset;
  return (
    // eslint-disable-next-line no-restricted-syntax -- predates ModalDialog; migrate it.
    <div className="attachment-modal" role="dialog" aria-modal="true">
      <div className="attachment-modal-panel">
        <header>
          <strong>{asset?.original_filename ?? "Unavailable attachment"}</strong>
          <button type="button" onClick={onClose} aria-label="Close">
            ×
          </button>
        </header>
        <div className="attachment-preview">
          {unavailable ? (
            <div className="attachment-file-panel attachment-file-panel--unavailable">
              <AlertTriangle size={24} aria-hidden="true" />
              <p>{assetDownloadMessage("asset_not_found")}</p>
            </div>
          ) : isImage && asset.preview_url ? (
            <img src={asset.preview_url} alt={asset.original_filename} />
          ) : asset.content_type === "application/pdf" && asset.preview_url ? (
            <iframe title={asset.original_filename} src={asset.preview_url} />
          ) : (
            <div className="attachment-file-panel">
              <span>{fileGlyph(asset.content_type)}</span>
              <p>{asset.content_type}</p>
            </div>
          )}
        </div>
        {downloadError ? (
          <p className="form-error" role="alert">
            {downloadError}
          </p>
        ) : null}
        <footer>
          <button type="button" onClick={onPrev} aria-label="Previous">
            ←
          </button>
          <button type="button" onClick={onNext} aria-label="Next">
            →
          </button>
          {!unavailable ? (
            <button type="button" onClick={() => void download(projectId, assetId)}>
              Download
            </button>
          ) : null}
          {asset?.preview_url ? (
            <a href={asset.preview_url} target="_blank" rel="noreferrer">
              Open in new tab
            </a>
          ) : null}
          {!readOnly ? (
            <>
              <input
                ref={replaceRef}
                type="file"
                className="attachment-file-input"
                onChange={(event) => onReplace(event.target.files)}
              />
              <button type="button" onClick={() => replaceRef.current?.click()}>
                Replace...
              </button>
              <button type="button" onClick={onDetach}>
                Detach
              </button>
            </>
          ) : null}
        </footer>
      </div>
    </div>
  );
}

function fileGlyph(contentType: string | undefined | null): string {
  if (contentType === "application/pdf") return "PDF";
  if (contentType?.includes("json")) return "JSON";
  return "FILE";
}
