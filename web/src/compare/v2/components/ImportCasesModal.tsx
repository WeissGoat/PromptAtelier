import { FolderOpen, Loader2, RotateCcw, Search, Trash2, Upload, X } from "lucide-react";
import { useCallback, useEffect, useRef, useState, type ChangeEvent, type DragEvent } from "react";

import { errorMessage } from "../../../api/client";
import {
  inspectImageFile,
  type ImportCasesByPathsResult,
  type InspectedImagePayload,
} from "../api";
import { extractImageFilesFromDataTransfer } from "../dropFiles";

const QUOTED_PATH_TOKEN_RE = /"([^"]+)"|(?:^|\s)'([^']+)'(?=\s|$)/g;
const UNQUOTED_PATH_SPLIT_RE = /\s+(?=(?:[A-Za-z]:[\\/]|\\\\))|(?<=\.(?:png|jpe?g|webp))\s+/i;

function splitUnquotedPathSegment(segment: string): string[] {
  const trimmed = segment.trim();
  if (!trimmed) return [];
  return trimmed
    .split(UNQUOTED_PATH_SPLIT_RE)
    .map((part) => part.trim().replace(/^["']+|["']+$/g, "").trim())
    .filter(Boolean);
}

export function parsePastedPaths(raw: string): string[] {
  const out: string[] = [];
  for (const rawLine of raw.split(/\r?\n/)) {
    const line = rawLine.trim();
    if (!line) continue;
    let cursor = 0;
    for (const match of line.matchAll(QUOTED_PATH_TOKEN_RE)) {
      const idx = match.index ?? 0;
      if (idx > cursor) {
        out.push(...splitUnquotedPathSegment(line.slice(cursor, idx)));
      }
      const quoted = (match[1] ?? match[2] ?? "").trim();
      if (quoted) out.push(quoted);
      cursor = idx + match[0].length;
    }
    if (cursor < line.length) {
      out.push(...splitUnquotedPathSegment(line.slice(cursor)));
    }
  }
  return out;
}

const MAX_INSPECT_CONCURRENCY = 4;

async function inspectWithRetry(file: File): Promise<InspectedImagePayload> {
  try {
    return await inspectImageFile(file);
  } catch (firstErr) {
    await new Promise((resolve) => window.setTimeout(resolve, 200));
    try {
      return await inspectImageFile(file);
    } catch {
      throw firstErr;
    }
  }
}

type ImportItem = {
  id: string;
  file: File;
  filename: string;
  status: "queued" | "inspecting" | "ready" | "error";
  inspected?: InspectedImagePayload;
  error?: string;
};

type ImportCasesModalProps = {
  isOpen: boolean;
  hasActiveExperiment: boolean;
  currentArtistName?: string | null;
  existingSourceHashes?: Set<string>;
  initialFiles?: File[] | FileList | null;
  onClose: () => void;
  onCommit: (
    items: InspectedImagePayload[],
    targetMode: "auto_artist" | "current_experiment",
  ) => Promise<void>;
  onImportPaths?: (options: {
    paths: string[];
    recursive?: boolean;
    dryRun?: boolean;
    artistFilter?: string;
    strictArtistMatch?: boolean;
  }) => Promise<ImportCasesByPathsResult | null>;
};

export function ImportCasesModal({
  isOpen,
  hasActiveExperiment,
  currentArtistName,
  existingSourceHashes,
  initialFiles,
  onClose,
  onCommit,
  onImportPaths,
}: ImportCasesModalProps) {
  const [inputTab, setInputTab] = useState<"upload" | "path">("upload");
  const [items, setItems] = useState<ImportItem[]>([]);
  const [targetMode, setTargetMode] = useState<"auto_artist" | "current_experiment">(
    hasActiveExperiment ? "current_experiment" : "auto_artist",
  );
  const [skipDifferentArtist, setSkipDifferentArtist] = useState(false);
  const [committing, setCommitting] = useState(false);
  const [pathText, setPathText] = useState("");
  const [recursive, setRecursive] = useState(true);
  const [pathPreviewing, setPathPreviewing] = useState(false);
  const [pathPreview, setPathPreview] = useState<ImportCasesByPathsResult | null>(null);
  const [pathImporting, setPathImporting] = useState(false);
  const [pathError, setPathError] = useState<string | null>(null);
  const [pathResult, setPathResult] = useState<ImportCasesByPathsResult | null>(null);
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const sessionIdRef = useRef(0);

  const handleFiles = useCallback(async (fileList: FileList | File[]) => {
    const valid = Array.from(fileList).filter(
      (f) => f.type.startsWith("image/") || /\.(png|jpe?g|webp)$/i.test(f.name),
    );
    if (valid.length === 0) return;

    const session = sessionIdRef.current;
    const placeholders: ImportItem[] = valid.map((f, idx) => ({
      id: `imp_${Date.now()}_${idx}_${Math.random().toString(36).slice(2, 6)}`,
      file: f,
      filename: f.name,
      status: "queued",
    }));
    setItems((prev) => [...prev, ...placeholders]);

    let nextCursor = 0;
    const workerCount = Math.min(MAX_INSPECT_CONCURRENCY, placeholders.length);
    const workers = Array.from({ length: workerCount }, async () => {
      while (nextCursor < placeholders.length) {
        if (sessionIdRef.current !== session) return;
        const target = placeholders[nextCursor++];
        if (!target) return;
        setItems((prev) =>
          prev.map((it) => (it.id === target.id ? { ...it, status: "inspecting", error: undefined } : it)),
        );
        try {
          const inspected = await inspectWithRetry(target.file);
          if (sessionIdRef.current !== session) return;
          setItems((prev) =>
            prev.map((it) => (it.id === target.id ? { ...it, status: "ready", inspected } : it)),
          );
        } catch (err) {
          if (sessionIdRef.current !== session) return;
          setItems((prev) =>
            prev.map((it) =>
              it.id === target.id ? { ...it, status: "error", error: errorMessage(err) } : it,
            ),
          );
        }
      }
    });
    await Promise.all(workers);
  }, []);

  const retryItem = useCallback(
    async (itemId: string) => {
      const target = items.find((it) => it.id === itemId && it.status === "error");
      if (!target) return;
      const session = sessionIdRef.current;
      setItems((prev) =>
        prev.map((it) => (it.id === itemId ? { ...it, status: "inspecting", error: undefined } : it)),
      );
      try {
        const inspected = await inspectWithRetry(target.file);
        if (sessionIdRef.current !== session) return;
        setItems((prev) =>
          prev.map((it) => (it.id === itemId ? { ...it, status: "ready", inspected } : it)),
        );
      } catch (err) {
        if (sessionIdRef.current !== session) return;
        setItems((prev) =>
          prev.map((it) =>
            it.id === itemId ? { ...it, status: "error", error: errorMessage(err) } : it,
          ),
        );
      }
    },
    [items],
  );

  useEffect(() => {
    sessionIdRef.current += 1;
    if (!isOpen) {
      setItems([]);
      setSkipDifferentArtist(false);
      setInputTab("upload");
      setPathText("");
      setPathPreview(null);
      setPathError(null);
      setPathResult(null);
      return;
    }
    setTargetMode(hasActiveExperiment ? "current_experiment" : "auto_artist");
    setSkipDifferentArtist(false);
    setPathPreview(null);
    setPathError(null);
    setPathResult(null);
    if (initialFiles && initialFiles.length > 0) {
      setInputTab("upload");
      void handleFiles(initialFiles);
    }
  }, [handleFiles, hasActiveExperiment, initialFiles, isOpen]);

  useEffect(() => {
    if (!isOpen) return;
    function onPaste(e: ClipboardEvent) {
      const clipItems = e.clipboardData?.items;
      if (!clipItems) return;
      const files: File[] = [];
      for (const ci of clipItems) {
        if (ci.kind === "file" && ci.type.startsWith("image/")) {
          const f = ci.getAsFile();
          if (f) files.push(f);
        }
      }
      if (files.length > 0) void handleFiles(files);
    }
    window.addEventListener("paste", onPaste);
    return () => window.removeEventListener("paste", onPaste);
  }, [handleFiles, isOpen]);

  if (!isOpen) return null;

  const readyItems = items.filter((it) => it.status === "ready" && it.inspected);
  const pendingInspectCount = items.filter(
    (it) => it.status === "queued" || it.status === "inspecting",
  ).length;
  const errorCount = items.filter((it) => it.status === "error").length;

  const normalizedCurrentArtist =
    currentArtistName && currentArtistName.trim() && currentArtistName.trim() !== "未分类"
      ? currentArtistName.trim().toLowerCase()
      : "";

  const seenHashes = new Set<string>();
  const duplicateItemIds = new Set<string>();
  const artistMismatchIds = new Set<string>();
  const artistSkippedIds = new Set<string>();
  const uniqueReadyItems: ImportItem[] = [];
  for (const it of readyItems) {
    const itemArtist = it.inspected?.artist?.trim().toLowerCase() || "";
    const isMismatch = Boolean(
      normalizedCurrentArtist &&
        targetMode === "current_experiment" &&
        itemArtist !== normalizedCurrentArtist,
    );
    if (isMismatch) {
      artistMismatchIds.add(it.id);
      if (skipDifferentArtist) {
        artistSkippedIds.add(it.id);
        continue;
      }
    }
    const h = it.inspected?.source_hash?.trim().toLowerCase();
    const existsInTarget = Boolean(
      h && targetMode === "current_experiment" && existingSourceHashes?.has(h),
    );
    const seenInBatch = Boolean(h && seenHashes.has(h));
    if (existsInTarget || seenInBatch) {
      duplicateItemIds.add(it.id);
    } else {
      if (h) seenHashes.add(h);
      uniqueReadyItems.push(it);
    }
  }
  const duplicateCount = duplicateItemIds.size;
  const artistSkippedCount = artistSkippedIds.size;
  const skipSummaryParts = [
    duplicateCount > 0 ? `${duplicateCount} 张重复` : null,
    artistSkippedCount > 0 ? `${artistSkippedCount} 张非当前画风` : null,
    errorCount > 0 ? `${errorCount} 张失败` : null,
  ].filter(Boolean);

  const parsedPaths = parsePastedPaths(pathText);

  const pathPreviewStats = (() => {
    if (!pathPreview) return null;
    const rawItems = pathPreview.previewItems ?? [];
    let readyCount = 0;
    let dupCount = 0;
    let mismatchCount = 0;
    const computedItems = rawItems.map((it) => {
      const artNorm = (it.artist ?? "").trim().toLowerCase();
      const isArtistMismatch =
        it.status === "artist_mismatch" ||
        Boolean(normalizedCurrentArtist && artNorm !== normalizedCurrentArtist);
      const willSkipArtist = skipDifferentArtist && isArtistMismatch;
      if (willSkipArtist) {
        mismatchCount += 1;
      } else if (it.status === "duplicate") {
        dupCount += 1;
      } else {
        readyCount += 1;
      }
      return { item: it, isArtistMismatch, willSkipArtist };
    });

    if (pathPreview.hasMorePreview) {
      // Fall back to server counts when preview list was truncated at 200 entries
      readyCount = pathPreview.importedCount;
      dupCount = pathPreview.skippedDuplicates;
      mismatchCount = pathPreview.skippedArtistMismatch ?? 0;
    }

    return {
      items: computedItems,
      readyCount,
      dupCount,
      mismatchCount,
      errorCount: pathPreview.errors?.length ?? 0,
    };
  })();

  async function previewPaths(nextSkipDifferentArtist = skipDifferentArtist) {
    if (!onImportPaths || !hasActiveExperiment || parsedPaths.length === 0) return;
    setPathPreviewing(true);
    setPathError(null);
    setPathResult(null);
    try {
      const res = await onImportPaths({
        paths: parsedPaths,
        recursive,
        dryRun: true,
        ...(nextSkipDifferentArtist && normalizedCurrentArtist && currentArtistName
          ? { artistFilter: currentArtistName.trim(), strictArtistMatch: true }
          : {}),
      });
      if (res) {
        setPathPreview(res);
      }
    } catch (err) {
      setPathError(errorMessage(err));
      setPathPreview(null);
    } finally {
      setPathPreviewing(false);
    }
  }

  async function submitPaths() {
    if (!onImportPaths || !hasActiveExperiment || parsedPaths.length === 0) return;
    setPathImporting(true);
    setPathError(null);
    setPathResult(null);
    try {
      const res = await onImportPaths({
        paths: parsedPaths,
        recursive,
        ...(skipDifferentArtist && normalizedCurrentArtist && currentArtistName
          ? { artistFilter: currentArtistName.trim(), strictArtistMatch: true }
          : {}),
      });
      if (!res) return;
      if (
        res.importedCount > 0 &&
        res.skippedDuplicates === 0 &&
        (res.skippedArtistMismatch ?? 0) === 0 &&
        (res.errors?.length ?? 0) === 0
      ) {
        onClose();
      } else {
        setPathResult(res);
        setPathPreview(null);
      }
    } catch (err) {
      setPathError(errorMessage(err));
    } finally {
      setPathImporting(false);
    }
  }

  async function submit() {
    if (uniqueReadyItems.length === 0) return;
    setCommitting(true);
    try {
      await onCommit(
        uniqueReadyItems.map((it) => it.inspected!),
        targetMode,
      );
      onClose();
    } finally {
      setCommitting(false);
    }
  }

  return (
    <div className="cv2-modal-backdrop" onClick={onClose} role="dialog">
      <div className="cv2-modal" onClick={(e) => e.stopPropagation()}>
        <div className="cv2-modal-header">
          <h3>
            <Upload size={16} /> 导入测试底图（支持图片与文件夹拖入）
          </h3>
          <button className="cv2-icon-btn" onClick={onClose} type="button">
            <X size={16} />
          </button>
        </div>

        <div className="cv2-modal-body">
          {onImportPaths ? (
            <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8 }}>
              <div className="cv2-segmented" role="tablist">
                <button
                  className={inputTab === "upload" ? "active" : ""}
                  onClick={() => setInputTab("upload")}
                  type="button"
                >
                  <Upload size={13} /> 拖入 / 选择文件
                </button>
                <button
                  className={inputTab === "path" ? "active" : ""}
                  disabled={!hasActiveExperiment}
                  onClick={() => setInputTab("path")}
                  title={hasActiveExperiment ? "后端直接从本地路径读取，零上传、零拷贝" : "请先选中或创建一个实验"}
                  type="button"
                >
                  <FolderOpen size={13} /> 粘贴本地路径
                </button>
              </div>
              {inputTab === "path" ? (
                <span className="cv2-hint">直接读磁盘，大批量 200+ 张秒导入</span>
              ) : null}
            </div>
          ) : null}

          {inputTab === "path" ? (
            <>
              <label className="cv2-field">
                <span>
                  本地文件或文件夹路径（支持换行或空格分隔、支持 Windows「复制文件地址」带引号路径）
                </span>
                <textarea
                  aria-label="本地路径列表"
                  className="cv2-input"
                  onChange={(e) => {
                    setPathText(e.target.value);
                    setPathPreview(null);
                    setPathResult(null);
                    setPathError(null);
                  }}
                  placeholder={'例如：\nD:\\AI\\design\\待投稿\\new\\new20261128\nD:\\AI\\1.png D:\\AI\\2.png'}
                  rows={4}
                  style={{ fontFamily: "monospace", fontSize: 12 }}
                  value={pathText}
                />
              </label>

              <div
                style={{
                  display: "flex",
                  alignItems: "center",
                  justifyContent: "space-between",
                  gap: 12,
                  flexWrap: "wrap",
                  fontSize: 12,
                  color: "#475569",
                }}
              >
                <div style={{ display: "flex", gap: 14, flexWrap: "wrap" }}>
                  <label style={{ display: "inline-flex", alignItems: "center", gap: 5, cursor: "pointer" }}>
                    <input
                      checked={recursive}
                      onChange={(e) => {
                        setRecursive(e.target.checked);
                        setPathPreview(null);
                      }}
                      type="checkbox"
                    />
                    <span>递归扫描子文件夹</span>
                  </label>
                  {normalizedCurrentArtist ? (
                    <label style={{ display: "inline-flex", alignItems: "center", gap: 5, cursor: "pointer" }}>
                      <input
                        checked={skipDifferentArtist}
                        onChange={(e) => {
                          const next = e.target.checked;
                          setSkipDifferentArtist(next);
                          if (pathPreview?.hasMorePreview) {
                            void previewPaths(next);
                          }
                        }}
                        type="checkbox"
                      />
                      <span>跳过非当前画风（{currentArtistName}）</span>
                    </label>
                  ) : null}
                </div>

                <button
                  className="cv2-btn secondary compact"
                  disabled={pathPreviewing || pathImporting || !hasActiveExperiment || parsedPaths.length === 0}
                  onClick={() => void previewPaths()}
                  type="button"
                >
                  {pathPreviewing ? <Loader2 className="spinning" size={12} /> : <Search size={12} />}
                  扫描预览 ({parsedPaths.length})
                </button>
              </div>

              <p className="cv2-hint" style={{ margin: 0 }}>
                已识别 {parsedPaths.length} 条路径 · 后端直接读取磁盘，不拷缓存、按当前实验 SHA-256 去重。
              </p>

              {pathError ? <div className="cv2-error-bar">{pathError}</div> : null}

              {pathPreview && pathPreviewStats ? (
                <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
                  <div className="cv2-scan-box" style={{ fontSize: 12 }}>
                    <strong>
                      预览结果：共 {pathPreview.totalScanned ?? pathPreviewStats.items.length} 张 · 将导入{" "}
                      {pathPreviewStats.readyCount} 张
                      {pathPreviewStats.dupCount > 0 ? ` · 重复跳过 ${pathPreviewStats.dupCount} 张` : ""}
                      {pathPreviewStats.mismatchCount > 0
                        ? ` · 非当前画风跳过 ${pathPreviewStats.mismatchCount} 张`
                        : ""}
                      {pathPreviewStats.errorCount > 0 ? ` · 失败 ${pathPreviewStats.errorCount} 项` : ""}
                    </strong>
                    {pathPreview.artists && pathPreview.artists.length > 0 ? (
                      <div className="cv2-badges-wrap" style={{ marginTop: 6 }}>
                        {pathPreview.artists.map((a) => (
                          <span className="cv2-badge cfg" key={a.name}>
                            {a.name} ({a.count}张)
                          </span>
                        ))}
                      </div>
                    ) : null}
                    {(pathPreview.errors?.length ?? 0) > 0 ? (
                      <ul style={{ margin: "6px 0 0", paddingLeft: 18, color: "#dc2626" }}>
                        {pathPreview.errors!.slice(0, 8).map((er, i) => (
                          <li key={i}>
                            <code>{er.path}</code>: {er.error}
                          </li>
                        ))}
                      </ul>
                    ) : null}
                  </div>

                  {pathPreviewStats.items.length > 0 ? (
                    <div
                      style={{
                        display: "flex",
                        flexDirection: "column",
                        gap: 6,
                        maxHeight: 220,
                        overflowY: "auto",
                      }}
                    >
                      {pathPreviewStats.items.map(({ item, isArtistMismatch, willSkipArtist }, idx) => (
                        <div
                          key={`${item.path ?? item.filename}_${idx}`}
                          style={{
                            display: "flex",
                            flexDirection: "column",
                            gap: 3,
                            padding: "6px 10px",
                            border: "1px solid #e2e8f0",
                            borderRadius: 6,
                            fontSize: 12,
                          }}
                        >
                          <strong style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                            {item.filename}
                          </strong>
                          <div className="cv2-badges-wrap">
                            {willSkipArtist ? (
                              <span className="cv2-badge muted">非当前画风，将跳过</span>
                            ) : isArtistMismatch ? (
                              <span className="cv2-badge negative">非当前画风</span>
                            ) : null}
                            {item.positionIssues?.map(reason => (
                              <span className="cv2-badge pending" key={reason}>待确认 · {reason}</span>
                            ))}
                            {item.status === "duplicate" ? (
                              <span className="cv2-badge muted">重复，将跳过</span>
                            ) : !willSkipArtist ? (
                              <span className="cv2-badge baseline">可导入</span>
                            ) : null}
                            <span className="cv2-badge cfg">
                              画师: {item.artist || "未识别 (未分类)"}
                            </span>
                            <span className="cv2-badge muted">Seed {item.seed ?? "-"}</span>
                            {item.scale != null ? (
                              <span className="cv2-badge muted">CFG {item.scale}</span>
                            ) : null}
                            {item.vibeCount ? (
                              <span className="cv2-badge vibe">Vibe×{item.vibeCount}</span>
                            ) : null}
                          </div>
                        </div>
                      ))}
                      {pathPreview.hasMorePreview ? (
                        <p className="cv2-hint" style={{ margin: "2px 0 0" }}>
                          仅展示前 200 项预览，实际将按总扫描数导入。
                        </p>
                      ) : null}
                    </div>
                  ) : null}
                </div>
              ) : null}

              {pathResult ? (
                <div className="cv2-scan-box" style={{ fontSize: 12 }}>
                  <strong>
                    导入完成：新增 {pathResult.importedCount} 张
                    {pathResult.skippedDuplicates > 0 ? ` · 跳过重复 ${pathResult.skippedDuplicates} 张` : ""}
                    {(pathResult.skippedArtistMismatch ?? 0) > 0
                      ? ` · 跳过非当前画风 ${pathResult.skippedArtistMismatch} 张`
                      : ""}
                    {(pathResult.errors?.length ?? 0) > 0 ? ` · 失败 ${pathResult.errors!.length} 项` : ""}
                  </strong>
                  {(pathResult.errors?.length ?? 0) > 0 ? (
                    <ul style={{ margin: "6px 0 0", paddingLeft: 18, color: "#dc2626" }}>
                      {pathResult.errors!.slice(0, 8).map((er, i) => (
                        <li key={i}>
                          <code>{er.path}</code>: {er.error}
                        </li>
                      ))}
                    </ul>
                  ) : null}
                </div>
              ) : null}
            </>
          ) : (
            <>
          <div
            className="cv2-dropzone"
            onClick={() => fileInputRef.current?.click()}
            onDragOver={(e: DragEvent<HTMLDivElement>) => {
              e.preventDefault();
              e.stopPropagation();
            }}
            onDrop={(e: DragEvent<HTMLDivElement>) => {
              e.preventDefault();
              e.stopPropagation();
              void extractImageFilesFromDataTransfer(e.dataTransfer).then((files) => {
                if (files.length > 0) void handleFiles(files);
              });
            }}
          >
            <input
              accept="image/png,image/jpeg,image/webp"
              multiple
              onChange={(e: ChangeEvent<HTMLInputElement>) => {
                if (e.target.files?.length) {
                  void handleFiles(e.target.files);
                  e.target.value = "";
                }
              }}
              ref={fileInputRef}
              style={{ display: "none" }}
              type="file"
            />
            <strong>点击多选 / 拖入多张图片或文件夹 / Ctrl+V 粘贴</strong>
            <p className="cv2-hint" style={{ margin: "4px 0 0" }}>
              自动提取 Prompt、Seed、CFG、Rescale、Vibe 信息，以及 PNG 内嵌的画师 (Artist) 标记
            </p>
          </div>

          <div style={{ display: "flex", gap: 12, fontSize: 12 }}>
            {hasActiveExperiment ? (
              <label style={{ display: "inline-flex", alignItems: "center", gap: 5, cursor: "pointer" }}>
                <input
                  checked={targetMode === "current_experiment"}
                  onChange={() => setTargetMode("current_experiment")}
                  type="radio"
                />
                <span>追加到当前实验</span>
              </label>
            ) : null}
            <label style={{ display: "inline-flex", alignItems: "center", gap: 5, cursor: "pointer" }}>
              <input
                checked={targetMode === "auto_artist"}
                onChange={() => setTargetMode("auto_artist")}
                type="radio"
              />
              <span>按识别到的画师自动归类（无则新建画师组）</span>
            </label>
          </div>

          {hasActiveExperiment && targetMode === "current_experiment" && normalizedCurrentArtist ? (
            <label
              style={{
                display: "inline-flex",
                alignItems: "center",
                gap: 5,
                fontSize: 12,
                cursor: "pointer",
                color: "#475569",
              }}
            >
              <input
                checked={skipDifferentArtist}
                onChange={(e) => setSkipDifferentArtist(e.target.checked)}
                type="checkbox"
              />
              <span>跳过非当前画风（{currentArtistName}）</span>
            </label>
          ) : null}

          {items.length > 0 ? (
            <div style={{ display: "flex", flexDirection: "column", gap: 6, maxHeight: 280, overflowY: "auto" }}>
              {items.map((it) => (
                <div
                  key={it.id}
                  style={{
                    display: "flex",
                    alignItems: "center",
                    justifyContent: "space-between",
                    gap: 8,
                    padding: "6px 10px",
                    border: "1px solid #e2e8f0",
                    borderRadius: 6,
                    fontSize: 12,
                  }}
                >
                  <div style={{ display: "flex", flexDirection: "column", gap: 3, minWidth: 0 }}>
                    <strong>{it.filename}</strong>
                    {it.status === "queued" ? (
                      <span className="cv2-hint">排队等待解析...</span>
                    ) : it.status === "inspecting" ? (
                      <span className="cv2-hint">
                        <Loader2 className="spinning" size={11} /> 解析元数据中...
                      </span>
                    ) : it.status === "error" ? (
                      <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                        <span style={{ color: "#dc2626" }}>{it.error}</span>
                        <button
                          className="cv2-btn secondary compact"
                          onClick={() => void retryItem(it.id)}
                          type="button"
                        >
                          <RotateCcw size={11} /> 重试
                        </button>
                      </div>
                    ) : it.inspected ? (
                      <div className="cv2-badges-wrap">
                        {artistSkippedIds.has(it.id) ? (
                          <span className="cv2-badge muted">非当前画风，将跳过</span>
                        ) : artistMismatchIds.has(it.id) ? (
                          <span className="cv2-badge negative">非当前画风</span>
                        ) : null}
                        {duplicateItemIds.has(it.id) ? (
                          <span className="cv2-badge muted">重复，将跳过</span>
                        ) : null}
                        <span className="cv2-badge cfg">
                          画师: {it.inspected.artist || "未识别 (未分类)"}
                        </span>
                        <span className="cv2-badge muted">Seed {it.inspected.seed ?? "-"}</span>
                        <span className="cv2-badge muted">CFG {it.inspected.scale}</span>
                        {it.inspected.vibe_summary?.count ? (
                          <span className="cv2-badge vibe">
                            Vibe×{it.inspected.vibe_summary.count} [
                            {it.inspected.vibe_summary.strengths.join(",")}]
                          </span>
                        ) : null}
                      </div>
                    ) : null}
                  </div>
                  <button
                    className="cv2-icon-btn xs danger"
                    onClick={() => setItems((prev) => prev.filter((x) => x.id !== it.id))}
                    type="button"
                  >
                    <Trash2 size={12} />
                  </button>
                </div>
              ))}
            </div>
          ) : null}
            </>
          )}
        </div>

        <div className="cv2-modal-footer">
          <button className="cv2-btn secondary" onClick={onClose} type="button">
            {inputTab === "path" && pathResult ? "完成" : "取消"}
          </button>
          {inputTab === "path" ? (
            <button
              className="cv2-btn primary"
              disabled={
                pathImporting ||
                pathPreviewing ||
                !hasActiveExperiment ||
                parsedPaths.length === 0 ||
                (pathPreviewStats !== null && pathPreviewStats.readyCount === 0)
              }
              onClick={() => void submitPaths()}
              type="button"
            >
              {pathImporting ? <Loader2 className="spinning" size={13} /> : null}
              {pathPreviewStats
                ? pathPreviewStats.readyCount > 0
                  ? `确认导入 ${pathPreviewStats.readyCount} 张底图`
                  : "无可导入图片（已全部跳过）"
                : parsedPaths.length > 0
                ? `直接导入 (${parsedPaths.length} 条路径)`
                : "导入路径中的底图"}
            </button>
          ) : (
            <button
              className="cv2-btn primary"
              disabled={committing || pendingInspectCount > 0 || uniqueReadyItems.length === 0}
              onClick={() => void submit()}
              type="button"
            >
              {committing ? <Loader2 className="spinning" size={13} /> : null}
              {uniqueReadyItems.length === 0 && skipSummaryParts.length > 0
                ? `无可导入图片（已跳过 ${skipSummaryParts.join("、")}）`
                : skipSummaryParts.length > 0
                ? `导入 ${uniqueReadyItems.length} 张底图（跳过 ${skipSummaryParts.join("、")}）`
                : `导入 ${uniqueReadyItems.length} 张底图`}
            </button>
          )}
        </div>
      </div>
    </div>
  );
}
