import {
  ArrowDown,
  ArrowUp,
  Check,
  Columns,
  LayoutGrid,
  MoveHorizontal,
  RotateCcw,
  Sparkles,
  Star,
  X,
  ZoomIn,
  ZoomOut,
} from "lucide-react";
import { useCallback, useEffect, useRef, useState, type MouseEvent, type WheelEvent } from "react";

import { imageUrl } from "../../../api/client";
import { pairPositionDiff } from "../pairPositions";
import { ActualDiffBadge } from "./ActualDiffBadge";
import { PositionContext } from "./PositionEditor";
import {
  formatActualDiffBadges,
  formatSimilarityPercent,
  pickPrimarySimilarity,
  similarityTone,
} from "../diffEngine";
import type { CellRating, ComparePairItem, DeepCompareVisualMode } from "../types";

type DeepCompareModalV2Props = {
  isOpen: boolean;
  items: ComparePairItem[];
  initialIndex: number;
  onClose: () => void;
  onRateItem?: (item: ComparePairItem, rating: CellRating | null) => void;
  onNoteItem?: (item: ComparePairItem, note: string) => void;
};

export function DeepCompareModalV2({
  isOpen,
  items,
  initialIndex,
  onClose,
  onRateItem,
  onNoteItem,
}: DeepCompareModalV2Props) {
  const [index, setIndex] = useState(initialIndex);
  const [peerId, setPeerId] = useState("");
  const [mode, setMode] = useState<DeepCompareVisualMode>("split");
  const [sliderPos, setSliderPos] = useState(50);
  const [isDragging, setIsDragging] = useState(false);
  const [activeFlicker, setActiveFlicker] = useState<"left" | "right">("right");
  const [zoom, setZoom] = useState(1);
  const [pan, setPan] = useState({ x: 0, y: 0 });
  const [isPanning, setIsPanning] = useState(false);
  const [noteDraft, setNoteDraft] = useState("");

  const stageRef = useRef<HTMLDivElement | null>(null);
  const panStartRef = useRef({ x: 0, y: 0 });

  useEffect(() => {
    if (isOpen) {
      setIndex(Math.min(Math.max(0, initialIndex), Math.max(0, items.length - 1)));
      setPeerId("");
    }
  }, [initialIndex, isOpen, items.length]);

  const original = items[index];
  const peer = original?.positionPeers?.find(p => p.variantId === peerId);
  const currentItem = peer ? { ...original, left: peer, leftVariantId: peer.variantId, similarity: undefined } : original;

  useEffect(() => {
    setNoteDraft(currentItem?.note ?? "");
  }, [currentItem?.id, currentItem?.note]);

  useEffect(() => {
    if (!isOpen) return;
    function onKeyDown(e: KeyboardEvent) {
      const target = e.target as HTMLElement | null;
      const inInput = target && (target.tagName === "INPUT" || target.tagName === "TEXTAREA");
      if (e.key === "Escape") {
        onClose();
      } else if (inInput) {
        return;
      } else if (e.key === "ArrowLeft" || e.key === "ArrowRight" || e.key === " ") {
        e.preventDefault();
        setActiveFlicker((prev) => (prev === "left" ? "right" : "left"));
      } else if (e.key === "ArrowUp") {
        e.preventDefault();
        setIndex((i) => Math.max(0, i - 1));
      } else if (e.key === "ArrowDown") {
        e.preventDefault();
        setIndex((i) => Math.min(items.length - 1, i + 1));
      }
    }
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [isOpen, items.length, onClose]);

  useEffect(() => {
    if (!isDragging && !isPanning) return;
    function onMove(e: globalThis.MouseEvent) {
      if (isDragging && stageRef.current) {
        const rect = stageRef.current.getBoundingClientRect();
        const percent = Math.min(100, Math.max(0, ((e.clientX - rect.left) / rect.width) * 100));
        setSliderPos(percent);
      } else if (isPanning) {
        const dx = e.clientX - panStartRef.current.x;
        const dy = e.clientY - panStartRef.current.y;
        setPan((prev) => ({ x: prev.x + dx, y: prev.y + dy }));
        panStartRef.current = { x: e.clientX, y: e.clientY };
      }
    }
    function onUp() {
      setIsDragging(false);
      setIsPanning(false);
    }
    window.addEventListener("mousemove", onMove);
    window.addEventListener("mouseup", onUp);
    return () => {
      window.removeEventListener("mousemove", onMove);
      window.removeEventListener("mouseup", onUp);
    };
  }, [isDragging, isPanning]);

  const handleStageMouseDown = useCallback((e: MouseEvent<HTMLDivElement>) => {
    if (e.button === 0 && stageRef.current) {
      const rect = stageRef.current.getBoundingClientRect();
      const percent = Math.min(100, Math.max(0, ((e.clientX - rect.left) / rect.width) * 100));
      setSliderPos(percent);
      setIsDragging(true);
    }
  }, []);

  const handleCanvasMouseDown = useCallback((e: MouseEvent<HTMLDivElement>) => {
    if (
      e.button === 1 ||
      e.button === 2 ||
      (e.button === 0 && e.altKey) ||
      (e.button === 0 && e.target === e.currentTarget)
    ) {
      e.preventDefault();
      setIsPanning(true);
      panStartRef.current = { x: e.clientX, y: e.clientY };
    }
  }, []);

  const handleWheel = useCallback((e: WheelEvent<HTMLDivElement>) => {
    e.preventDefault();
    const delta = e.deltaY < 0 ? 0.15 : -0.15;
    setZoom((z) => Math.min(4, Math.max(0.25, Math.round((z + delta) * 100) / 100)));
  }, []);

  if (!isOpen || !currentItem) return null;

  const leftUrl = imageUrl(currentItem.left.path);
  const rightUrl = imageUrl(currentItem.right.path);
  const diff = pairPositionDiff(currentItem.left, currentItem.right) ?? currentItem.right.actualDiff;
  const diffBadges = diff ? formatActualDiffBadges(diff) : [];

  return (
    <div className="cv2-modal-backdrop" role="dialog">
      <div className="cv2-dc-dialog">
        <div className="cv2-dc-header">
          <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
            <strong>深度视觉对比</strong>
            <span style={{ fontSize: 12, color: "#94a3b8" }}>
              {currentItem.caseName} · <strong>{currentItem.left.label}</strong> vs{" "}
              <strong>{currentItem.right.label}</strong>
            </span>
            {!!original.positionPeers?.length && (
              <select className="cv2-input compact cv2-position-peer" aria-label="左图对比列"
                value={peer?.variantId ?? ""} onChange={e => setPeerId(e.target.value)}>
                <option value="">左图 · {original.left.label}</option>
                {original.positionPeers.map(p => <option key={p.variantId} value={p.variantId}>左图 · {p.label}</option>)}
              </select>
            )}
            {items.length > 1 ? (
              <div style={{ display: "inline-flex", alignItems: "center", gap: 4 }}>
                <button
                  className="cv2-btn secondary compact"
                  disabled={index === 0}
                  onClick={() => setIndex((i) => Math.max(0, i - 1))}
                  title="上一张底图 (↑)"
                  type="button"
                >
                  <ArrowUp size={12} />
                </button>
                <span style={{ fontSize: 12 }}>
                  {index + 1}/{items.length}
                </span>
                <button
                  className="cv2-btn secondary compact"
                  disabled={index >= items.length - 1}
                  onClick={() => setIndex((i) => Math.min(items.length - 1, i + 1))}
                  title="下一张底图 (↓)"
                  type="button"
                >
                  <ArrowDown size={12} />
                </button>
              </div>
            ) : null}
          </div>

          <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
            <div className="cv2-segmented">
              <button
                className={mode === "split" ? "active" : ""}
                onClick={() => setMode("split")}
                type="button"
              >
                <Columns size={13} /> 卷帘
              </button>
              <button
                className={mode === "flicker" ? "active" : ""}
                onClick={() => setMode("flicker")}
                type="button"
              >
                <Sparkles size={13} /> 瞬切
              </button>
              <button
                className={mode === "side-by-side" ? "active" : ""}
                onClick={() => setMode("side-by-side")}
                type="button"
              >
                <LayoutGrid size={13} /> 并排同步
              </button>
            </div>

            <div style={{ display: "inline-flex", alignItems: "center", gap: 4 }}>
              <button
                className="cv2-icon-btn"
                onClick={() => setZoom((z) => Math.max(0.25, z - 0.25))}
                type="button"
              >
                <ZoomOut size={13} />
              </button>
              <span style={{ fontSize: 12, minWidth: 42, textAlign: "center" }}>
                {Math.round(zoom * 100)}%
              </span>
              <button
                className="cv2-icon-btn"
                onClick={() => setZoom((z) => Math.min(4, z + 0.25))}
                type="button"
              >
                <ZoomIn size={13} />
              </button>
              <button
                className="cv2-icon-btn"
                onClick={() => {
                  setZoom(1);
                  setPan({ x: 0, y: 0 });
                  setSliderPos(50);
                }}
                title="重置视角"
                type="button"
              >
                <RotateCcw size={13} />
              </button>
            </div>

            <button className="cv2-icon-btn" onClick={onClose} title="关闭 (Esc)" type="button">
              <X size={16} />
            </button>
          </div>
        </div>

        <div
          className="cv2-dc-canvas"
          onContextMenu={(e) => e.preventDefault()}
          onMouseDown={handleCanvasMouseDown}
          onWheel={handleWheel}
        >
          {mode === "split" ? (
            <div
              className="split-slider-stage"
              onMouseDown={handleStageMouseDown}
              ref={stageRef}
              style={{
                transform: `scale(${zoom}) translate(${pan.x}px, ${pan.y}px)`,
                transformOrigin: "center center",
              }}
            >
              <img alt={currentItem.left.label} className="split-stage-img left-img" draggable={false} src={leftUrl} />
              <span className="image-layer-label left">左: {currentItem.left.label}</span>
              <div
                className="split-overlay-container"
                style={{ clipPath: `inset(0 0 0 ${sliderPos}%)` }}
              >
                <img
                  alt={currentItem.right.label}
                  className="split-stage-img right-img"
                  draggable={false}
                  src={rightUrl}
                />
                <span className="image-layer-label right">右: {currentItem.right.label}</span>
              </div>
              <div
                className="split-slider-handle"
                onMouseDown={(e) => {
                  e.stopPropagation();
                  setIsDragging(true);
                }}
                style={{ left: `${sliderPos}%` }}
              >
                <div className="slider-handle-line" />
                <div className="slider-handle-grabber">
                  <MoveHorizontal size={14} />
                </div>
              </div>
            </div>
          ) : mode === "flicker" ? (
            <div
              className="flicker-container"
              onClick={() => setActiveFlicker((p) => (p === "left" ? "right" : "left"))}
              style={{
                transform: `scale(${zoom}) translate(${pan.x}px, ${pan.y}px)`,
                transformOrigin: "center center",
              }}
            >
              <img
                alt={activeFlicker === "left" ? currentItem.left.label : currentItem.right.label}
                className="flicker-image"
                draggable={false}
                src={activeFlicker === "left" ? leftUrl : rightUrl}
              />
              <div className="flicker-indicator-bar">
                <span className={`flicker-badge ${activeFlicker === "left" ? "active" : ""}`}>
                  A: {currentItem.left.label}
                </span>
                <span className={`flicker-badge ${activeFlicker === "right" ? "active" : ""}`}>
                  B: {currentItem.right.label}
                </span>
                <span className="flicker-shortcut-hint">← / → / 空格切帧 · ↑ / ↓ 切底图</span>
              </div>
            </div>
          ) : (
            <div className="cv2-dc-side-by-side">
              <div className="cv2-dc-pane">
                <span className="image-layer-label left">{currentItem.left.label}</span>
                <img
                  alt={currentItem.left.label}
                  draggable={false}
                  src={leftUrl}
                  style={{
                    transform: `scale(${zoom}) translate(${pan.x}px, ${pan.y}px)`,
                    transformOrigin: "center center",
                  }}
                />
              </div>
              <div className="cv2-dc-pane">
                <span className="image-layer-label right">{currentItem.right.label}</span>
                <img
                  alt={currentItem.right.label}
                  draggable={false}
                  src={rightUrl}
                  style={{
                    transform: `scale(${zoom}) translate(${pan.x}px, ${pan.y}px)`,
                    transformOrigin: "center center",
                  }}
                />
              </div>
            </div>
          )}
        </div>

        {!!diff?.positions?.length && <details className="cv2-position-detail">
          <summary>查看词块位置 {peer && "· 同一词块，新增 0，删除 0"}</summary>
          {diff.positions.map((c, i) => <div key={i} className="cv2-position-pair">
            <div>{c.start != null || c.previous ? <>
              <strong>{c.origin ?? "原词序"}</strong>
              <PositionContext text={currentItem.left[c.channel] ?? ""} index={c.start ?? c.at} size={c.block.length} />
            </> : "原图未插入"}</div>
            <div><strong>{c.target}</strong>
              <PositionContext text={currentItem.right[c.channel] ?? ""} index={c.at} size={c.block.length} />
            </div>
          </div>)}
        </details>}
        <div className="cv2-dc-footer">
          <div className="cv2-badges-wrap">
            {diffBadges.length > 0 ? (
              diffBadges.map((badge, i) => <ActualDiffBadge badge={badge} key={i} />)
            ) : (
              <span className="cv2-badge muted">无实际参数/提示词差异</span>
            )}
          </div>

          <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
            {currentItem.right.params ? (
              <span style={{ color: "#94a3b8", fontSize: 11 }}>
                CFG {currentItem.right.params.scale}
                {currentItem.right.params.cfg_rescale != null
                  ? ` · Rescale ${currentItem.right.params.cfg_rescale}`
                  : ""}
                {currentItem.right.vibe
                  ? ` · Vibe ${
                      currentItem.right.vibe.mode === "off"
                        ? "Off"
                        : `[${currentItem.right.vibe.strengths.join(", ")}]`
                    }`
                  : ""}
              </span>
            ) : null}

            {(() => {
              const primary = pickPrimarySimilarity(currentItem.similarity, false);
              const pct = formatSimilarityPercent(primary?.score);
              if (!primary || !pct) return null;
              return (
                <span
                  className={`cv2-sim-pill ${similarityTone(primary.score.similarity)}`}
                  title={`dHash 距离: ${primary.score.dhashDistance ?? "-"}`}
                >
                  {primary.label}相似度 {pct} (dHash {primary.score.dhashDistance ?? "-"})
                </span>
              );
            })()}

            {onNoteItem ? (
              <input
                className="cv2-dc-note-input"
                onBlur={() => {
                  if ((currentItem.note ?? "") !== noteDraft) {
                    onNoteItem(currentItem, noteDraft);
                  }
                }}
                onChange={(e) => setNoteDraft(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Enter") {
                    e.preventDefault();
                    onNoteItem(currentItem, noteDraft);
                  }
                }}
                placeholder="给 Agent 留备注 (Enter 保存)..."
                type="text"
                value={noteDraft}
              />
            ) : null}

            {onRateItem ? (
              <div className="cv2-rating-group">
                {(
                  [
                    ["star", Star, "推荐"],
                    ["pass", Check, "可用"],
                    ["fail", X, "翻车"],
                  ] as const
                ).map(([rKey, IconComp, label]) => (
                  <button
                    className={`cv2-rate-btn ${currentItem.rating === rKey ? `active ${rKey}` : ""}`}
                    key={rKey}
                    onClick={() =>
                      onRateItem(currentItem, currentItem.rating === rKey ? null : rKey)
                    }
                    type="button"
                  >
                    <IconComp size={11} /> {label}
                  </button>
                ))}
              </div>
            ) : null}
          </div>
        </div>
      </div>
    </div>
  );
}
