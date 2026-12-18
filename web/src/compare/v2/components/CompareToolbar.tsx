import {
  Eye,
  FolderInput,
  Grid3x3,
  ImagePlus,
  Layers,
  Loader2,
  Maximize2,
  Play,
  RefreshCw,
  RotateCcw,
  SlidersHorizontal,
  Sparkles,
  Square,
} from "lucide-react";
import { useState } from "react";

import type { JobRecord } from "../../../api/types";
import type {
  CompareArtist,
  CompareBatchJobSnapshot,
  CompareExperiment,
  CompareViewMode,
} from "../types";
import { ArtistTags } from "./ArtistTags";

type CompareToolbarProps = {
  artist: CompareArtist | null;
  experiment: CompareExperiment | null;
  viewMode: CompareViewMode;
  recipeDrawerOpen: boolean;
  pendingCount: number;
  activeJob: JobRecord | null;
  onChangeViewMode: (mode: CompareViewMode) => void;
  onToggleRecipeDrawer: () => void;
  onOpenImportCases: () => void;
  onOpenImportFolderAppend: () => void;
  onOpenSweep: () => void;
  onRunPending: () => void;
  onCancelRun: () => void;
  onResumeRun: () => void;
  onRenameExperiment: (name: string) => void;
  onSyncNow?: () => void;
  onOpenPureGallery?: () => void;
};

export function CompareToolbar({
  artist,
  experiment,
  viewMode,
  recipeDrawerOpen,
  pendingCount,
  activeJob,
  onChangeViewMode,
  onToggleRecipeDrawer,
  onOpenImportCases,
  onOpenImportFolderAppend,
  onOpenSweep,
  onRunPending,
  onCancelRun,
  onResumeRun,
  onRenameExperiment,
  onSyncNow,
  onOpenPureGallery,
}: CompareToolbarProps) {
  const [editingTitle, setEditingTitle] = useState(false);
  const [titleDraft, setTitleDraft] = useState("");

  const jobSnap = (activeJob?.result ?? null) as CompareBatchJobSnapshot | null;
  const isJobRunning = activeJob && ["queued", "running", "cancelling"].includes(activeJob.status);
  const isJobInterrupted =
    activeJob &&
    ["cancelled", "interrupted", "failed"].includes(activeJob.status) &&
    jobSnap &&
    jobSnap.counts.succeeded < jobSnap.total;

  return (
    <header className="cv2-toolbar">
      <div className="cv2-toolbar-top">
        <div className="cv2-toolbar-title-area">
          {artist ? (
            <>
              <span className="cv2-artist-chip" title={artist.name}>{artist.name}</span>
              <ArtistTags key={artist.id} artist={artist} variants={experiment?.variants} />
            </>
          ) : null}
          {experiment ? (
            editingTitle ? (
              <input
                autoFocus
                className="cv2-title-input"
                onBlur={() => {
                  if (titleDraft.trim() && titleDraft.trim() !== experiment.name) {
                    onRenameExperiment(titleDraft.trim());
                  }
                  setEditingTitle(false);
                }}
                onChange={(e) => setTitleDraft(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Enter") {
                    if (titleDraft.trim() && titleDraft.trim() !== experiment.name) {
                      onRenameExperiment(titleDraft.trim());
                    }
                    setEditingTitle(false);
                  }
                  if (e.key === "Escape") setEditingTitle(false);
                }}
                value={titleDraft}
              />
            ) : (
              <h2
                className="cv2-exp-title"
                onClick={() => {
                  setTitleDraft(experiment.name);
                  setEditingTitle(true);
                }}
                title="点击编辑实验名称"
              >
                {experiment.name}
              </h2>
            )
          ) : (
            <h2 className="cv2-exp-title">Compare Studio (对比工坊)</h2>
          )}
        </div>

        <div className="cv2-toolbar-actions">
          <div className="cv2-segmented" role="tablist">
            <button
              className={viewMode === "matrix" ? "active" : ""}
              onClick={() => onChangeViewMode("matrix")}
              type="button"
            >
              <Grid3x3 size={14} /> 矩阵视图
            </button>
            <button
              className={viewMode === "diff-group" ? "active" : ""}
              onClick={() => onChangeViewMode("diff-group")}
              type="button"
            >
              <Layers size={14} /> 按 Diff 分组
            </button>
            <button
              className={viewMode === "case-focus" ? "active" : ""}
              onClick={() => onChangeViewMode("case-focus")}
              type="button"
            >
              <Eye size={14} /> 单图精调
            </button>
          </div>

          {experiment && onOpenPureGallery ? (
            <button
              className="cv2-btn secondary"
              onClick={onOpenPureGallery}
              title="全屏纯图大视图：只看高清大图、向下无缝滚动 (快捷键 F)"
              type="button"
            >
              <Maximize2 size={14} /> 纯图大视图
            </button>
          ) : null}

          <button className="cv2-btn secondary" onClick={onOpenImportCases} type="button">
            <ImagePlus size={14} /> 导入底图
          </button>

          {onSyncNow ? (
            <button
              className="cv2-btn secondary"
              onClick={onSyncNow}
              title="同步 Agent 或后台最新实验更新"
              type="button"
            >
              <RefreshCw size={14} /> 同步
            </button>
          ) : null}

          {experiment ? (
            <>
              <button
                className="cv2-btn secondary"
                onClick={onOpenImportFolderAppend}
                title="将本地对比目录追加合并到当前实验"
                type="button"
              >
                <FolderInput size={14} /> 追加对比目录
              </button>
              <button
                className={`cv2-btn ${recipeDrawerOpen ? "primary-soft" : "secondary"}`}
                onClick={onToggleRecipeDrawer}
                type="button"
              >
                <SlidersHorizontal size={14} /> 变体配方 ({experiment.variants.length})
              </button>
              <button className="cv2-btn secondary" onClick={onOpenSweep} type="button">
                <Sparkles size={14} /> 参数扫描
              </button>
              <button
                className="cv2-btn primary"
                disabled={Boolean(isJobRunning) || pendingCount === 0}
                onClick={onRunPending}
                type="button"
              >
                <Play size={14} /> 运行未完成 ({pendingCount})
              </button>
            </>
          ) : null}
        </div>
      </div>

      {isJobRunning && jobSnap ? (
        <div className="cv2-job-banner running" role="status">
          <div className="cv2-job-info">
            <Loader2 className="spinning" size={15} />
            <span>
              后台出图运行中：已完成{" "}
              <strong>
                {jobSnap.counts.succeeded + jobSnap.counts.failed}/{jobSnap.total}
              </strong>
              {jobSnap.counts.failed > 0 ? `（失败 ${jobSnap.counts.failed}）` : ""} · 刷新或关闭页面也会继续执行
            </span>
          </div>
          <button className="cv2-btn danger compact" onClick={onCancelRun} type="button">
            <Square size={12} /> 停止排队
          </button>
        </div>
      ) : null}

      {isJobInterrupted && jobSnap ? (
        <div className="cv2-job-banner warning" role="status">
          <div className="cv2-job-info">
            <span>
              任务已暂停（{activeJob?.status}）：已完成 {jobSnap.counts.succeeded}/{jobSnap.total}
              {jobSnap.aborted_reason ? ` · ${jobSnap.aborted_reason}` : ""}
            </span>
          </div>
          <button className="cv2-btn primary compact" onClick={onResumeRun} type="button">
            <RotateCcw size={12} /> 继续剩余项
          </button>
        </div>
      ) : null}
    </header>
  );
}
