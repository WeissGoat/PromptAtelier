import { FolderInput, ImagePlus, Loader2, Layers, Upload, X } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { errorMessage } from "../api/client";
import { ArtistSidebar } from "../compare/v2/components/ArtistSidebar";
import { CaseFocusView } from "../compare/v2/components/CaseFocusView";
import { CompareToolbar } from "../compare/v2/components/CompareToolbar";
import { DeepCompareModalV2 } from "../compare/v2/components/DeepCompareModalV2";
import { DiffGroupView } from "../compare/v2/components/DiffGroupView";
import { ExperimentPager } from "../compare/v2/components/ExperimentPager";
import { ExperimentBriefBanner } from "../compare/v2/components/ExperimentBriefBanner";
import { ImportCasesModal } from "../compare/v2/components/ImportCasesModal";
import { ImportFolderModal } from "../compare/v2/components/ImportFolderModal";
import { HistoryImport } from "../compare/v2/components/HistoryImport";
import type { HistoryController } from "../compare/v2/useCustomHistory";
import { MatrixView } from "../compare/v2/components/MatrixView";
import { PureGalleryView } from "../compare/v2/components/PureGalleryView";
import { VariantRecipeDrawer } from "../compare/v2/components/VariantRecipeDrawer";
import { getCaseDuplicateMap } from "../compare/v2/diffEngine";
import { extractImageFilesFromDataTransfer } from "../compare/v2/dropFiles";
import type { ComparePairItem, CompareViewMode, OpenCompareDetailPayload } from "../compare/v2/types";
import { readCompareHashParams, useCompareV2Workspace } from "../compare/v2/useCompareV2Workspace";
import "../compare/v2/compareV2.css";
import { ImageDetailDialog } from "../components/ImageDetailDialog";
import type { OpenImageNodeInCustom } from "../workspace/useOpenImageNodeInCustom";

function hasDraggedFiles(dt: DataTransfer | null): boolean {
  if (!dt) return false;
  if (dt.types && Array.from(dt.types).includes("Files")) return true;
  return (dt.files?.length ?? 0) > 0;
}

export function CompareStudio({ onOpenNode, history }: { onOpenNode?: OpenImageNodeInCustom; history?: HistoryController }) {
  const ws = useCompareV2Workspace();
  const [historyOpen, setHistoryOpen] = useState(false);

  const [sidebarCollapsed, setSidebarCollapsed] = useState(false);
  const [viewMode, setViewMode] = useState<CompareViewMode>(
    () => readCompareHashParams().view ?? "matrix",
  );

  useEffect(() => {
    function syncViewFromHash() {
      const hp = readCompareHashParams();
      if (hp.view) setViewMode(hp.view);
    }
    window.addEventListener("hashchange", syncViewFromHash);
    return () => window.removeEventListener("hashchange", syncViewFromHash);
  }, []);

  useEffect(() => {
    if (typeof window === "undefined") return;
    if (!window.location.hash.startsWith("#/compare")) return;
    if (!ws.activeArtistId && !ws.activeExperimentId) return;
    const params = new URLSearchParams();
    if (ws.activeArtistId) params.set("artist", ws.activeArtistId);
    if (ws.activeExperimentId) params.set("exp", ws.activeExperimentId);
    params.set("view", viewMode);
    const nextHash = `#/compare?${params.toString()}`;
    if (window.location.hash !== nextHash) {
      window.history.replaceState(null, "", nextHash);
    }
  }, [viewMode, ws.activeArtistId, ws.activeExperimentId]);
  const [recipeDrawerOpen, setRecipeDrawerOpen] = useState(false);
  const [sweepModalOpen, setSweepModalOpen] = useState(false);
  const [importCasesOpen, setImportCasesOpen] = useState(false);
  const [droppedFiles, setDroppedFiles] = useState<File[] | null>(null);
  const [isGlobalDragging, setIsGlobalDragging] = useState(false);
  const dragDepthRef = useRef(0);

  const [importFolderState, setImportFolderState] = useState<{
    isOpen: boolean;
    mode: "create_new" | "append_current";
  }>({ isOpen: false, mode: "create_new" });

  const [deepCompareState, setDeepCompareState] = useState<{
    isOpen: boolean;
    items: ComparePairItem[];
    startIndex: number;
  }>({ isOpen: false, items: [], startIndex: 0 });

  const [detailState, setDetailState] = useState<OpenCompareDetailPayload | null>(null);
  const [pureGalleryState, setPureGalleryState] = useState<{
    isOpen: boolean;
    initialCaseId?: string;
    initialVariantId?: string;
  }>({ isOpen: false });

  const canOpenPureGallery = Boolean(ws.experiment && ws.experiment.cases.length > 0);
  useEffect(() => {
    if (!canOpenPureGallery && pureGalleryState.isOpen) {
      setPureGalleryState({ isOpen: false });
    }
  }, [canOpenPureGallery, pureGalleryState.isOpen]);

  useEffect(() => {
    function onToggleGalleryKey(e: KeyboardEvent) {
      if (e.key !== "f" && e.key !== "F") return;
      if (e.ctrlKey || e.metaKey || e.altKey) return;
      if (!canOpenPureGallery) return;
      if (historyOpen || importCasesOpen || importFolderState.isOpen || deepCompareState.isOpen || detailState) return;
      const target = e.target as HTMLElement | null;
      if (
        target &&
        (target.tagName === "INPUT" ||
          target.tagName === "TEXTAREA" ||
          target.tagName === "SELECT" ||
          target.isContentEditable)
      ) {
        return;
      }
      e.preventDefault();
      setPureGalleryState((prev) => ({ isOpen: !prev.isOpen }));
    }
    window.addEventListener("keydown", onToggleGalleryKey);
    return () => window.removeEventListener("keydown", onToggleGalleryKey);
  }, [
    canOpenPureGallery,
    historyOpen,
    deepCompareState.isOpen,
    detailState,
    importCasesOpen,
    importFolderState.isOpen,
  ]);

  const isRunning = Boolean(
    ws.activeJob && ["queued", "running", "cancelling"].includes(ws.activeJob.status),
  );

  const pendingCount = useMemo(() => {
    if (!ws.experiment) return 0;
    if (ws.experiment.page) return ws.experiment.page.pendingCount;
    let count = 0;
    for (const sc of ws.experiment.cases) {
      const row = ws.experiment.cells[sc.id] ?? {};
      const dupMap = getCaseDuplicateMap(sc, ws.experiment.variants, row);
      for (const variant of ws.experiment.variants) {
        const info = dupMap.get(variant.id);
        if (!info?.isRunnable) continue;
        const cell = row[variant.id];
        if (cell?.status !== "succeeded" || !cell.resultImage?.path) {
          count += 1;
        }
      }
    }
    return count;
  }, [ws.experiment]);

  const openDroppedFiles = useCallback((files: File[]) => {
    if (files.length === 0) return;
    setDroppedFiles(files);
    setImportCasesOpen(true);
  }, []);

  // Global drag-and-drop prevention + recursive file/folder extraction
  useEffect(() => {
    function onDragEnter(e: DragEvent) {
      if (!hasDraggedFiles(e.dataTransfer)) return;
      e.preventDefault();
      dragDepthRef.current += 1;
      setIsGlobalDragging(true);
    }

    function onDragOver(e: DragEvent) {
      if (!hasDraggedFiles(e.dataTransfer)) return;
      e.preventDefault();
      if (e.dataTransfer) {
        e.dataTransfer.dropEffect = "copy";
      }
    }

    function onDragLeave(e: DragEvent) {
      if (!hasDraggedFiles(e.dataTransfer)) return;
      dragDepthRef.current = Math.max(0, dragDepthRef.current - 1);
      if (dragDepthRef.current === 0) {
        setIsGlobalDragging(false);
      }
    }

    function onDrop(e: DragEvent) {
      if (!hasDraggedFiles(e.dataTransfer)) return;
      e.preventDefault();
      dragDepthRef.current = 0;
      setIsGlobalDragging(false);
      if (historyOpen) return;
      void extractImageFilesFromDataTransfer(e.dataTransfer).then((files) => {
        if (files.length > 0) {
          openDroppedFiles(files);
        }
      });
    }

    window.addEventListener("dragenter", onDragEnter);
    window.addEventListener("dragover", onDragOver);
    window.addEventListener("dragleave", onDragLeave);
    window.addEventListener("drop", onDrop);
    return () => {
      window.removeEventListener("dragenter", onDragEnter);
      window.removeEventListener("dragover", onDragOver);
      window.removeEventListener("dragleave", onDragLeave);
      window.removeEventListener("drop", onDrop);
    };
  }, [openDroppedFiles, historyOpen]);

  // Global paste
  useEffect(() => {
    function onPaste(e: ClipboardEvent) {
      if (historyOpen || importCasesOpen || importFolderState.isOpen || deepCompareState.isOpen) return;
      const items = e.clipboardData?.items;
      if (!items) return;
      const files: File[] = [];
      for (const item of items) {
        if (item.kind === "file" && item.type.startsWith("image/")) {
          const f = item.getAsFile();
          if (f) files.push(f);
        }
      }
      if (files.length > 0) {
        openDroppedFiles(files);
      }
    }
    window.addEventListener("paste", onPaste);
    return () => window.removeEventListener("paste", onPaste);
  }, [historyOpen, deepCompareState.isOpen, importCasesOpen, importFolderState.isOpen, openDroppedFiles]);

  return (
    <div className="cv2-shell" data-testid="compare-studio-v2">
      {isGlobalDragging && !importCasesOpen ? (
        <div className="cv2-global-drop-overlay" data-testid="cv2-global-drop-overlay">
          <div className="cv2-global-drop-card">
            <Upload size={26} />
            <span>松开即可导入拖入的图片或文件夹中的图片</span>
          </div>
        </div>
      ) : null}

      <ArtistSidebar
        activeArtistId={ws.activeArtistId}
        activeExperimentId={ws.activeExperimentId}
        index={ws.index}
        isCollapsed={sidebarCollapsed}
        onCreateArtist={async (name) => {
          await ws.addArtist(name);
        }}
        onCreateExperiment={async (artistId, name) => {
          await ws.addExperiment(artistId, name);
        }}
        onDeleteArtist={ws.removeArtist}
        onDeleteExperiment={ws.removeExperiment}
        onImportFolderNew={() => setImportFolderState({ isOpen: true, mode: "create_new" })}
        onRenameArtist={ws.renameArtist}
        onReviewExperiment={ws.markReviewed}
        onSelectArtist={(id) => void ws.selectArtist(id)}
        onSelectExperiment={(id) => void ws.selectExperiment(id)}
        onToggleCollapse={() => setSidebarCollapsed((c) => !c)}
      />

      <main className="cv2-main">
        {history && <div className="cv2-history-entry"><button onClick={() => { setHistoryOpen(true); void history.refresh(); }}>
          <FolderInput size={15} /> 从 Custom 历史导入{history.listing?.pendingRuns ? " · " + history.listing.pendingRuns + " 批待导入" : ""}
        </button></div>}
        {history && historyOpen && <HistoryImport history={history} onClose={() => setHistoryOpen(false)}
          onOpen={async (artist, experiment) => { await ws.refreshIndex(artist, experiment); setHistoryOpen(false); }} />}
        <CompareToolbar
          activeJob={ws.activeJob}
          artist={ws.activeArtist}
          experiment={ws.experiment}
          onCancelRun={() => void ws.cancelActiveRun()}
          onChangeViewMode={setViewMode}
          onOpenImportCases={() => {
            setDroppedFiles(null);
            setImportCasesOpen(true);
          }}
          onOpenImportFolderAppend={() =>
            setImportFolderState({ isOpen: true, mode: "append_current" })
          }
          onOpenPureGallery={() => setPureGalleryState({ isOpen: true })}
          onOpenSweep={() => {
            setRecipeDrawerOpen(true);
            setSweepModalOpen(true);
          }}
          onRenameExperiment={ws.renameExperiment}
          onResumeRun={() => void ws.resumeActiveRun()}
          onRunPending={() => {
            void ws.runCells(undefined, true).catch((err) => ws.setError(errorMessage(err)));
          }}
          onSyncNow={() => void ws.syncNow()}
          onToggleRecipeDrawer={() => setRecipeDrawerOpen((o) => !o)}
          pendingCount={pendingCount}
          recipeDrawerOpen={recipeDrawerOpen}
          viewMode={viewMode}
        />

        {ws.experiment ? (
          <VariantRecipeDrawer
            experiment={ws.experiment}
            isOpen={recipeDrawerOpen}
            onAddSweep={ws.addSweepVariants}
            onAddVariant={ws.addVariant}
            onClose={() => setRecipeDrawerOpen(false)}
            onCloseSweep={() => setSweepModalOpen(false)}
            onDuplicateVariant={ws.duplicateVariant}
            onRemoveVariant={ws.removeVariant}
            onReorderVariants={ws.reorderVariants}
            onUpdateVariant={ws.updateVariant}
            onBindRole={ws.bindRole}
            onPatchCell={ws.updateCellOverride}
            sweepModalOpen={sweepModalOpen}
          />
        ) : null}

        <div className="cv2-canvas">
          {ws.error ? (
            <div className="cv2-error-bar">
              <span>{ws.error}</span>
              <button className="cv2-icon-btn xs" onClick={() => ws.setError(null)} type="button">
                <X size={12} />
              </button>
            </div>
          ) : null}

          <ExperimentBriefBanner brief={ws.experiment?.brief} />
          {ws.experiment?.page && !ws.loadingExperiment && viewMode !== "diff-group" && (
            <ExperimentPager key={ws.experiment.id} page={ws.experiment.page}
              busy={ws.loadingPage} onPage={ws.changePage} />
          )}

          {ws.loadingIndex || ws.loadingExperiment ? (
            <div className="cv2-empty-state">
              <Loader2 className="spinning" size={24} />
              <span>正在加载 Compare Studio 工作区...</span>
            </div>
          ) : !ws.experiment ? (
            <div className="cv2-empty-state">
              <Layers size={32} />
              <h3 style={{ margin: 0 }}>按画师管理的提示词与参数对比工坊</h3>
              <p className="cv2-hint" style={{ margin: 0 }}>
                拖入图片或文件夹、Ctrl+V 粘贴图片自动按画师归类，或从左侧「导入目录新建实验」扫描本地脚本对比文件夹。
              </p>
              <div className="cv2-empty-actions">
                <button
                  className="cv2-btn primary"
                  onClick={() => {
                    setDroppedFiles(null);
                    setImportCasesOpen(true);
                  }}
                  type="button"
                >
                  <ImagePlus size={15} /> 导入测试底图
                </button>
                <button
                  className="cv2-btn secondary"
                  onClick={() => setImportFolderState({ isOpen: true, mode: "create_new" })}
                  type="button"
                >
                  <FolderInput size={15} /> 导入目录新建实验
                </button>
              </div>
            </div>
          ) : ws.experiment.page?.query && ws.experiment.cases.length === 0 && viewMode !== "diff-group" ? (
            <div className="cv2-empty">没有匹配的底图，请更换搜索词或清空搜索。</div>
          ) : (ws.experiment.page?.caseCount ?? ws.experiment.cases.length) === 0 ? (
            <div className="cv2-empty-state">
              <ImagePlus size={30} />
              <h3 style={{ margin: 0 }}>当前实验「{ws.experiment.name}」还没有底图</h3>
              <p className="cv2-hint" style={{ margin: 0 }}>
                拖拽 PNG 或文件夹到页面任意处、Ctrl+V 粘贴图片，或点击下方按钮导入底图 / 追加本地对比目录。
              </p>
              <div className="cv2-empty-actions">
                <button
                  className="cv2-btn primary"
                  onClick={() => {
                    setDroppedFiles(null);
                    setImportCasesOpen(true);
                  }}
                  type="button"
                >
                  <ImagePlus size={14} /> 导入测试底图
                </button>
                <button
                  className="cv2-btn secondary"
                  onClick={() => setImportFolderState({ isOpen: true, mode: "append_current" })}
                  type="button"
                >
                  <FolderInput size={14} /> 追加对比目录
                </button>
              </div>
            </div>
          ) : viewMode === "matrix" ? (
            <MatrixView
              key={JSON.stringify([ws.experiment.id, ws.experiment.page?.offset, ws.experiment.page?.query])}
              onRunColumn={(vid) => {
                void ws.runCells(undefined, true, [vid]).catch((err) => ws.setError(errorMessage(err)));
              }}
              experiment={ws.experiment}
              isRunning={isRunning}
              onOpenDeepCompare={(items, startIndex) =>
                setDeepCompareState({ isOpen: true, items, startIndex })
              }
              onOpenImageDetail={setDetailState}
              onOpenPureGallery={(target) =>
                setPureGalleryState({
                  isOpen: true,
                  initialCaseId: target?.caseId,
                  initialVariantId: target?.variantId,
                })
              }
              onRateCell={(cid, vid, rating) => void ws.rateCell(cid, vid, rating)}
              onRemoveCase={ws.removeCase}
              onRunCells={(cellKeys, skipCompleted) => {
                void ws
                  .runCells(cellKeys, skipCompleted)
                  .catch((err) => ws.setError(errorMessage(err)));
              }}
              onToggleVariantVisible={(vid, visible) =>
                ws.updateVariant(vid, { visible }, true)
              }
            />
          ) : viewMode === "diff-group" ? (
            <DiffGroupView
              key={ws.experiment.id}
              artistId={ws.activeArtistId}
              experiment={ws.experiment}
              onOpenDeepCompare={(items, startIndex) =>
                setDeepCompareState({ isOpen: true, items, startIndex })
              }
              onOpenImageDetail={setDetailState}
              onRateCell={(cid, vid, rating, expId) => void ws.rateCell(cid, vid, rating, expId)}
            />
          ) : (
            <CaseFocusView
              key={JSON.stringify([ws.experiment.id, ws.experiment.page?.offset, ws.experiment.page?.query])}
              experiment={ws.experiment}
              isRunning={isRunning}
              onOpenDeepCompare={(items, startIndex) =>
                setDeepCompareState({ isOpen: true, items, startIndex })
              }
              onOpenImageDetail={setDetailState}
              onRateCell={(cid, vid, rating) => void ws.rateCell(cid, vid, rating)}
              onRunCells={(cellKeys, skipCompleted) => {
                void ws
                  .runCells(cellKeys, skipCompleted)
                  .catch((err) => ws.setError(errorMessage(err)));
              }}
            />
          )}
        </div>
      </main>

      {pureGalleryState.isOpen && ws.experiment && ws.experiment.cases.length > 0 ? (
        <PureGalleryView
          key={ws.experiment.id}
          onPage={ws.changePage}
          experiment={ws.experiment}
          hasActiveChildModal={Boolean(detailState || deepCompareState.isOpen)}
          initialCaseId={pureGalleryState.initialCaseId}
          initialVariantId={pureGalleryState.initialVariantId}
          onClose={() => setPureGalleryState({ isOpen: false })}
          onOpenDeepCompare={(items, startIndex) =>
            setDeepCompareState({ isOpen: true, items, startIndex })
          }
          onOpenImageDetail={setDetailState}
          onRateCell={(cid, vid, rating) => void ws.rateCell(cid, vid, rating)}
          onToggleVariantVisible={(vid, visible) =>
            ws.updateVariant(vid, { visible }, true)
          }
        />
      ) : null}

      <DeepCompareModalV2
        initialIndex={deepCompareState.startIndex}
        isOpen={deepCompareState.isOpen}
        items={deepCompareState.items}
        onClose={() => setDeepCompareState((prev) => ({ ...prev, isOpen: false }))}
        onNoteItem={(item, note) => {
          if (!item.rightVariantId) return;
          void ws.noteCell(item.caseId, item.rightVariantId, note, item.experimentId);
          const trimmed = note.trim() || undefined;
          setDeepCompareState((prev) => ({
            ...prev,
            items: prev.items.map((it) =>
              it.id === item.id ? { ...it, note: trimmed } : it,
            ),
          }));
        }}
        onRateItem={(item, rating) => {
          if (!item.rightVariantId) return;
          void ws.rateCell(item.caseId, item.rightVariantId, rating, item.experimentId);
          setDeepCompareState((prev) => ({
            ...prev,
            items: prev.items.map((it) =>
              it.id === item.id ? { ...it, rating: rating ?? undefined } : it,
            ),
          }));
        }}
      />

      <ImportCasesModal
        currentArtistName={ws.activeArtist?.name ?? null}
        existingSourceHashes={
          new Set(
            (ws.experiment?.cases ?? [])
              .map((c) => c.template.sourceImage?.sourceHash?.trim().toLowerCase())
              .filter((h): h is string => Boolean(h)),
          )
        }
        hasActiveExperiment={Boolean(ws.experiment)}
        initialFiles={droppedFiles}
        isOpen={importCasesOpen}
        onClose={() => {
          setImportCasesOpen(false);
          setDroppedFiles(null);
        }}
        onCommit={ws.addInspectedCases}
        onImportPaths={ws.importCasesFromPaths}
      />

      <ImportFolderModal
        currentExperiment={
          ws.experiment
            ? {
                id: ws.experiment.id,
                name: ws.experiment.name,
                artistName: ws.activeArtist?.name,
              }
            : null
        }
        defaultMode={importFolderState.mode}
        isOpen={importFolderState.isOpen}
        onClose={() => setImportFolderState((prev) => ({ ...prev, isOpen: false }))}
        onImported={async ({ artistId, expId }) => {
          await ws.refreshIndex(artistId ?? null, expId ?? null);
        }}
      />

      {detailState && ((detailState.items?.length ?? 0) > 0 || (detailState.series?.length ?? 0) > 0) ? (
        <ImageDetailDialog
          initialIndex={detailState.index}
          initialSeriesIndex={detailState.seriesIndex}
          items={detailState.items}
          onClose={() => setDetailState(null)}
          onOpenNode={onOpenNode}
          series={detailState.series}
        />
      ) : null}
    </div>
  );
}
