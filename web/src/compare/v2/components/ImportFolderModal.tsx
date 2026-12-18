import { FolderInput, Loader2, Search, X } from "lucide-react";
import { useEffect, useState } from "react";

import { errorMessage } from "../../../api/client";
import { commitExternalCompareFolder, scanExternalCompareFolder } from "../api";
import type { FolderScanResult } from "../types";

type ImportFolderModalProps = {
  isOpen: boolean;
  defaultMode?: "create_new" | "append_current";
  currentExperiment?: { id: string; name: string; artistName?: string } | null;
  onClose: () => void;
  onImported: (result: { artistId?: string; expId?: string }) => Promise<void>;
};

export function ImportFolderModal({
  isOpen,
  defaultMode = "create_new",
  currentExperiment,
  onClose,
  onImported,
}: ImportFolderModalProps) {
  const [folderPath, setFolderPath] = useState("");
  const [limit, setLimit] = useState(100);
  const [offset, setOffset] = useState(0);
  const [scanning, setScanning] = useState(false);
  const [committing, setCommitting] = useState(false);
  const [scanResult, setScanResult] = useState<FolderScanResult | null>(null);
  const [importTargetMode, setImportTargetMode] = useState<"create_new" | "append_current">(defaultMode);
  const [artistMode, setArtistMode] = useState<"auto_split" | "single_artist">("auto_split");
  const [customArtistName, setCustomArtistName] = useState("");
  const [experimentName, setExperimentName] = useState("");
  const [skipDifferentArtist, setSkipDifferentArtist] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (isOpen) {
      setImportTargetMode(defaultMode === "append_current" && currentExperiment ? "append_current" : "create_new");
      setSkipDifferentArtist(false);
      setError(null);
    }
  }, [currentExperiment, defaultMode, isOpen]);

  if (!isOpen) return null;

  async function handleScan() {
    if (!folderPath.trim()) return;
    setScanning(true);
    setError(null);
    try {
      const res = await scanExternalCompareFolder({
        path: folderPath.trim(),
        limit,
        offset,
      });
      setScanResult(res);
    } catch (err) {
      setError(errorMessage(err));
      setScanResult(null);
    } finally {
      setScanning(false);
    }
  }

  async function handleCommit() {
    if (!folderPath.trim()) return;
    setCommitting(true);
    setError(null);
    try {
      const res = await commitExternalCompareFolder({
        path: folderPath.trim(),
        artistMode,
        artistName: artistMode === "single_artist" ? customArtistName.trim() : undefined,
        experimentName: experimentName.trim() || undefined,
        limit,
        offset,
        ...(importTargetMode === "append_current" && currentExperiment
          ? {
              targetExperimentId: currentExperiment.id,
              ...(skipDifferentArtist &&
              currentExperiment.artistName &&
              currentExperiment.artistName.trim() &&
              currentExperiment.artistName.trim() !== "未分类"
                ? { includeArtists: [currentExperiment.artistName.trim()] }
                : {}),
            }
          : {}),
      });
      const firstExp = res.experiments[0];
      await onImported({
        artistId: firstExp?.artistId,
        expId: firstExp?.id,
      });
      onClose();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setCommitting(false);
    }
  }

  return (
    <div className="cv2-modal-backdrop" onClick={onClose} role="dialog">
      <div className="cv2-modal" onClick={(e) => e.stopPropagation()}>
        <div className="cv2-modal-header">
          <h3>
            <FolderInput size={16} />{" "}
            {importTargetMode === "append_current" && currentExperiment
              ? `追加对比目录到「${currentExperiment.name}」`
              : "导入本地对比目录（新建实验）"}
          </h3>
          <button className="cv2-icon-btn" onClick={onClose} type="button">
            <X size={16} />
          </button>
        </div>

        <div className="cv2-modal-body">
          {currentExperiment ? (
            <div style={{ display: "flex", gap: 12, fontSize: 12 }}>
              <label style={{ display: "inline-flex", alignItems: "center", gap: 5, cursor: "pointer" }}>
                <input
                  checked={importTargetMode === "append_current"}
                  onChange={() => setImportTargetMode("append_current")}
                  type="radio"
                />
                <span>
                  追加到当前实验「<strong>{currentExperiment.name}</strong>」（自动对齐变体列并去重）
                </span>
              </label>
              <label style={{ display: "inline-flex", alignItems: "center", gap: 5, cursor: "pointer" }}>
                <input
                  checked={importTargetMode === "create_new"}
                  onChange={() => setImportTargetMode("create_new")}
                  type="radio"
                />
                <span>新建独立实验</span>
              </label>
            </div>
          ) : null}

          {currentExperiment &&
          importTargetMode === "append_current" &&
          currentExperiment.artistName &&
          currentExperiment.artistName.trim() &&
          currentExperiment.artistName.trim() !== "未分类" ? (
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
              <span>只追加当前画风「{currentExperiment.artistName}」（跳过其他画风）</span>
            </label>
          ) : null}

          <label className="cv2-field">
            <span>本地目录路径（单次对比目录 或 包含多个子目录的父目录）</span>
            <div style={{ display: "flex", gap: 6 }}>
              <input
                className="cv2-input"
                onChange={(e) => setFolderPath(e.target.value)}
                placeholder="例如：G:\ai_auto\20251021\blackboard_tags_machine_1760979122_3_1760979162 或 G:\ai_auto\20251021"
                value={folderPath}
              />
              <button
                className="cv2-btn primary"
                disabled={scanning || !folderPath.trim()}
                onClick={() => void handleScan()}
                type="button"
              >
                {scanning ? <Loader2 className="spinning" size={14} /> : <Search size={14} />}
                扫描预览
              </button>
            </div>
          </label>

          <div className="cv2-editor-grid-2">
            <label className="cv2-field">
              <span>每次最多导入子目录数（防止超大目录卡顿）</span>
              <select
                className="cv2-input"
                onChange={(e) => setLimit(Number(e.target.value))}
                value={limit}
              >
                <option value={50}>50 组</option>
                <option value={100}>100 组</option>
                <option value={200}>200 组</option>
                <option value={500}>500 组</option>
                <option value={0}>全部导入</option>
              </select>
            </label>
            <label className="cv2-field">
              <span>起始偏移 (Offset)</span>
              <input
                className="cv2-input"
                min={0}
                onChange={(e) => setOffset(Math.max(0, Number(e.target.value)))}
                type="number"
                value={offset}
              />
            </label>
          </div>

          {error ? <div className="cv2-error-bar">{error}</div> : null}

          {scanResult ? (
            <>
              <div className="cv2-scan-preview-grid">
                <div className="cv2-scan-box">
                  <strong>目录识别结果</strong>
                  <p style={{ margin: "4px 0" }}>
                    类型：{scanResult.mode === "single_folder" ? "单组对比目录" : "批量多子目录"} · 共发现{" "}
                    <strong>{scanResult.total_case_dirs}</strong> 组，本次扫描{" "}
                    <strong>{scanResult.scanned_count}</strong> 组 ({scanResult.total_images_scanned} 张 PNG)
                  </p>
                  <div className="cv2-badges-wrap">
                    {scanResult.artists.map((a) => (
                      <span className="cv2-badge cfg" key={a.name}>
                        {a.name} ({a.caseCount}组)
                      </span>
                    ))}
                  </div>
                </div>

                <div className="cv2-scan-box">
                  <strong>识别到的变体差异列 ({scanResult.variant_signatures.length})</strong>
                  <div className="cv2-badges-wrap" style={{ marginTop: 6 }}>
                    {scanResult.variant_signatures.slice(0, 12).map((vs) => (
                      <span className={`cv2-badge ${vs.isBaseline ? "baseline" : "vibe"}`} key={vs.key}>
                        {vs.name} ×{vs.count}
                      </span>
                    ))}
                  </div>
                </div>
              </div>

              {importTargetMode === "create_new" ? (
                <div className="cv2-editor-grid-2">
                  <label className="cv2-field">
                    <span>画师归类方式</span>
                    <select
                      className="cv2-input"
                      onChange={(e) => setArtistMode(e.target.value as "auto_split" | "single_artist")}
                      value={artistMode}
                    >
                      <option value="auto_split">按 PNG 内嵌 artist 自动拆分组</option>
                      <option value="single_artist">全部归入指定画师</option>
                    </select>
                  </label>

                  {artistMode === "single_artist" ? (
                    <label className="cv2-field">
                      <span>指定画师名称</span>
                      <input
                        className="cv2-input"
                        onChange={(e) => setCustomArtistName(e.target.value)}
                        placeholder="输入画师名"
                        value={customArtistName}
                      />
                    </label>
                  ) : (
                    <label className="cv2-field">
                      <span>实验名称（可选，留空用目录名）</span>
                      <input
                        className="cv2-input"
                        onChange={(e) => setExperimentName(e.target.value)}
                        placeholder="例如：20251021 Vibe 强度对比"
                        value={experimentName}
                      />
                    </label>
                  )}
                </div>
              ) : null}
            </>
          ) : null}
        </div>

        <div className="cv2-modal-footer">
          <button className="cv2-btn secondary" onClick={onClose} type="button">
            取消
          </button>
          <button
            className="cv2-btn primary"
            disabled={committing || !scanResult || scanResult.scanned_count === 0}
            onClick={() => void handleCommit()}
            type="button"
          >
            {committing ? <Loader2 className="spinning" size={14} /> : null}
            {importTargetMode === "append_current"
              ? "确认追加到当前实验"
              : "确认导入新建实验"}
          </button>
        </div>
      </div>
    </div>
  );
}
