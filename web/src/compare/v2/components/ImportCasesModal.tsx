import { Loader2, Trash2, Upload, X } from "lucide-react";
import { useCallback, useEffect, useRef, useState, type ChangeEvent, type DragEvent } from "react";

import { errorMessage } from "../../../api/client";
import { inspectImageFile, type InspectedImagePayload } from "../api";
import { extractImageFilesFromDataTransfer } from "../dropFiles";

type ImportItem = {
  id: string;
  filename: string;
  status: "inspecting" | "ready" | "error";
  inspected?: InspectedImagePayload;
  error?: string;
};

type ImportCasesModalProps = {
  isOpen: boolean;
  hasActiveExperiment: boolean;
  initialFiles?: File[] | FileList | null;
  onClose: () => void;
  onCommit: (
    items: InspectedImagePayload[],
    targetMode: "auto_artist" | "current_experiment",
  ) => Promise<void>;
};

export function ImportCasesModal({
  isOpen,
  hasActiveExperiment,
  initialFiles,
  onClose,
  onCommit,
}: ImportCasesModalProps) {
  const [items, setItems] = useState<ImportItem[]>([]);
  const [targetMode, setTargetMode] = useState<"auto_artist" | "current_experiment">(
    hasActiveExperiment ? "current_experiment" : "auto_artist",
  );
  const [committing, setCommitting] = useState(false);
  const fileInputRef = useRef<HTMLInputElement | null>(null);

  const handleFiles = useCallback(async (fileList: FileList | File[]) => {
    const valid = Array.from(fileList).filter(
      (f) => f.type.startsWith("image/") || /\.(png|jpe?g|webp)$/i.test(f.name),
    );
    if (valid.length === 0) return;

    const placeholders: ImportItem[] = valid.map((f, idx) => ({
      id: `imp_${Date.now()}_${idx}_${Math.random().toString(36).slice(2, 6)}`,
      filename: f.name,
      status: "inspecting",
    }));
    setItems((prev) => [...prev, ...placeholders]);

    await Promise.all(
      valid.map(async (file, idx) => {
        const pid = placeholders[idx].id;
        try {
          const inspected = await inspectImageFile(file);
          setItems((prev) =>
            prev.map((it) => (it.id === pid ? { ...it, status: "ready", inspected } : it)),
          );
        } catch (err) {
          setItems((prev) =>
            prev.map((it) =>
              it.id === pid ? { ...it, status: "error", error: errorMessage(err) } : it,
            ),
          );
        }
      }),
    );
  }, []);

  useEffect(() => {
    if (!isOpen) {
      setItems([]);
      return;
    }
    setTargetMode(hasActiveExperiment ? "current_experiment" : "auto_artist");
    if (initialFiles && initialFiles.length > 0) {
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
  const inspectingCount = items.filter((it) => it.status === "inspecting").length;

  async function submit() {
    if (readyItems.length === 0) return;
    setCommitting(true);
    try {
      await onCommit(
        readyItems.map((it) => it.inspected!),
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
                    {it.status === "inspecting" ? (
                      <span className="cv2-hint">
                        <Loader2 className="spinning" size={11} /> 解析元数据中...
                      </span>
                    ) : it.status === "error" ? (
                      <span style={{ color: "#dc2626" }}>{it.error}</span>
                    ) : it.inspected ? (
                      <div className="cv2-badges-wrap">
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
        </div>

        <div className="cv2-modal-footer">
          <button className="cv2-btn secondary" onClick={onClose} type="button">
            取消
          </button>
          <button
            className="cv2-btn primary"
            disabled={committing || inspectingCount > 0 || readyItems.length === 0}
            onClick={() => void submit()}
            type="button"
          >
            {committing ? <Loader2 className="spinning" size={13} /> : null}
            导入 {readyItems.length} 张底图
          </button>
        </div>
      </div>
    </div>
  );
}
