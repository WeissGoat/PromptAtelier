import { Check, ChevronLeft, ChevronRight, Columns, Play, Star, X as XIcon } from "lucide-react";
import { useMemo, useState } from "react";

import { thumbUrl } from "../../../api/client";
import type { ImageDetailItem, ImageDetailSeries } from "../../../components/ImageDetailDialog";
import {
  formatActualDiffBadges,
  formatActualDiffLabel,
  formatSimilarityPercent,
  pickPrimarySimilarity,
  resolveCellEffective,
  similarityTone,
} from "../diffEngine";
import { positionPeers } from "../pairPositions";
import { ActualDiffBadge } from "./ActualDiffBadge";
import type { CellRating, CompareExperiment, ComparePairItem, OpenCompareDetailPayload } from "../types";

type CaseFocusViewProps = {
  experiment: CompareExperiment;
  isRunning: boolean;
  onRunCells: (cellKeys: Array<{ caseId: string; variantId: string }>, skipCompleted?: boolean) => void;
  onRateCell: (caseId: string, variantId: string, rating: CellRating | null) => void;
  onOpenDeepCompare: (items: ComparePairItem[], startIndex: number) => void;
  onOpenImageDetail: (payload: OpenCompareDetailPayload) => void;
};

export function CaseFocusView({
  experiment,
  isRunning,
  onRunCells,
  onRateCell,
  onOpenDeepCompare,
  onOpenImageDetail,
}: CaseFocusViewProps) {
  const [caseIndex, setCaseIndex] = useState(0);
  const [showFullPrompt, setShowFullPrompt] = useState(false);

  const safeIdx = Math.min(caseIndex, Math.max(0, experiment.cases.length - 1));
  const currentCase = experiment.cases[safeIdx] ?? null;

  const baselineVariant = useMemo(
    () => experiment.variants.find((v) => v.role === "baseline") ?? experiment.variants[0] ?? null,
    [experiment.variants],
  );

  if (!currentCase) {
    return <div className="cv2-view-bar">当前实验还没有底图，请先导入底图。</div>;
  }

  const row = experiment.cells[currentCase.id] ?? {};
  const sourcePath = currentCase.template.sourceImage?.sourcePath;
  const visibleVariants = experiment.variants.filter((v) => v.visible !== false);

  const allCaseSeries: ImageDetailSeries[] = experiment.cases
    .map((sc) => {
      const scRow = experiment.cells[sc.id] ?? {};
      const sp = sc.template.sourceImage?.sourcePath;
      const hasBase = Boolean(baselineVariant && scRow[baselineVariant.id]?.resultImage?.path);
      const items: ImageDetailItem[] = [];
      if (sp) {
        items.push({
          path: sp,
          columnKey: "__source__",
          label: "底图原图",
          name: `${sc.name} · 底图原图`,
          badge: `原图 · #${sc.template.seed}`,
          isControlGroup: !hasBase,
        });
      }
      for (const v of visibleVariants) {
        const p = scRow[v.id]?.resultImage?.path;
        if (!p) continue;
        const isBase = v.role === "baseline";
        const res = resolveCellEffective(sc, v, scRow[v.id]?.cellOverride);
        items.push({
          path: p,
          columnKey: v.id,
          label: v.name,
          name: `${sc.name} · ${v.name}`,
          badge: isBase ? "对照组 (基准)" : formatActualDiffLabel(res.actualDiff, false),
          isControlGroup: isBase,
        });
      }
      return { id: sc.id, title: sc.name, items };
    })
    .filter((s) => s.items.length > 0);

  function openFocusDetail(targetPath: string) {
    const sIdx = allCaseSeries.findIndex((s) => s.id === currentCase.id);
    if (sIdx < 0) return;
    const colIdx = allCaseSeries[sIdx].items.findIndex((it) => it.path === targetPath);
    onOpenImageDetail({
      series: allCaseSeries,
      seriesIndex: sIdx,
      index: Math.max(0, colIdx),
    });
  }

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 10, flex: 1, minHeight: 0 }}>
      <div className="cv2-view-bar">
        <div className="cv2-view-bar-group">
          <button
            className="cv2-btn secondary compact"
            disabled={safeIdx === 0}
            onClick={() => setCaseIndex((i) => Math.max(0, i - 1))}
            type="button"
          >
            <ChevronLeft size={14} /> 上一张底图
          </button>
          <select
            className="cv2-input compact"
            onChange={(e) => setCaseIndex(Number(e.target.value))}
            value={safeIdx}
          >
            {experiment.cases.map((c, idx) => (
              <option key={c.id} value={idx}>
                {(experiment.page?.offset ?? 0) + idx + 1}/{experiment.page?.total ?? experiment.cases.length} · {c.name}
              </option>
            ))}
          </select>
          <button
            className="cv2-btn secondary compact"
            disabled={safeIdx >= experiment.cases.length - 1}
            onClick={() => setCaseIndex((i) => Math.min(experiment.cases.length - 1, i + 1))}
            type="button"
          >
            下一张底图 <ChevronRight size={14} />
          </button>
        </div>

        <div className="cv2-view-bar-group">
          <span className="cv2-meta-pill">Seed: {currentCase.template.seed}</span>
          <span className="cv2-meta-pill">
            {currentCase.template.width}×{currentCase.template.height}
          </span>
          <span className="cv2-meta-pill">CFG {currentCase.template.scale}</span>
          {currentCase.template.cfg_rescale != null ? (
            <span className="cv2-meta-pill">Rescale {currentCase.template.cfg_rescale}</span>
          ) : null}
          {currentCase.template.vibeSummary?.count ? (
            <span className="cv2-meta-pill">
              Vibe×{currentCase.template.vibeSummary.count} [
              {currentCase.template.vibeSummary.strengths.join(", ")}]
            </span>
          ) : null}
          <button
            className="cv2-link-btn"
            onClick={() => setShowFullPrompt((p) => !p)}
            type="button"
          >
            {showFullPrompt ? "收起基准 Prompt" : "展开基准 Prompt"}
          </button>
        </div>
      </div>

      {showFullPrompt ? (
        <div className="cv2-view-bar" style={{ fontFamily: "monospace", fontSize: 11, whiteSpace: "pre-wrap" }}>
          {currentCase.template.prompt || "(空)"}
        </div>
      ) : null}

      <div className="cv2-case-focus-grid" style={{ overflowY: "auto", flex: 1 }}>
        {sourcePath ? (
          <div className="cv2-focus-card">
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
              <strong style={{ fontSize: 13 }}>底图原图</strong>
              <span className="cv2-badge baseline">Source</span>
            </div>
            <div className="cv2-cell-img-box">
              <img
                alt="底图原图"
                onClick={() => openFocusDetail(sourcePath)}
                src={thumbUrl(sourcePath, 480)}
              />
            </div>
          </div>
        ) : null}

        {visibleVariants.map((variant) => {
          const cell = row[variant.id] ?? { status: "idle" as const };
          const resolved = resolveCellEffective(currentCase, variant, cell.cellOverride);
          const badges = formatActualDiffBadges(resolved.actualDiff, {
            isBaseline: variant.role === "baseline",
            isNoOp: resolved.isNoOp,
          });
          const basePath =
            (baselineVariant ? row[baselineVariant.id]?.resultImage?.path : undefined) ?? sourcePath;

          return (
            <div className="cv2-focus-card" key={variant.id}>
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 6 }}>
                <div style={{ display: "flex", alignItems: "center", gap: 6, minWidth: 0 }}>
                  <strong style={{ fontSize: 13 }}>{variant.name}</strong>
                  {(() => {
                    const primary = pickPrimarySimilarity(cell.similarity, variant.role === "baseline");
                    const pct = formatSimilarityPercent(primary?.score);
                    if (!primary || !pct) return null;
                    return (
                      <span
                        className={`cv2-sim-pill ${similarityTone(primary.score.similarity)}`}
                        title={`${primary.label}相似度 ${pct} · dHash ${primary.score.dhashDistance ?? "-"}`}
                      >
                        {primary.label} {pct}
                      </span>
                    );
                  })()}
                </div>
                <div className="cv2-rating-group">
                  {(
                    [
                      ["star", Star],
                      ["pass", Check],
                      ["fail", XIcon],
                    ] as const
                  ).map(([rKey, IconComp]) => (
                    <button
                      className={`cv2-rate-btn ${cell.rating === rKey ? `active ${rKey}` : ""}`}
                      key={rKey}
                      onClick={() =>
                        onRateCell(currentCase.id, variant.id, cell.rating === rKey ? null : rKey)
                      }
                      type="button"
                    >
                      <IconComp size={11} />
                    </button>
                  ))}
                </div>
              </div>

              <div className="cv2-cell-img-box" style={{ minHeight: 220 }}>
                {cell.resultImage?.path ? (
                  <>
                    <img
                      alt={variant.name}
                      onClick={() => openFocusDetail(cell.resultImage!.path)}
                      src={thumbUrl(cell.resultImage.path, 480)}
                    />
                    <div className="cv2-cell-overlay">
                      {basePath && variant.id !== baselineVariant?.id ? (
                        <button
                          className="cv2-overlay-btn"
                          onClick={() =>
                            onOpenDeepCompare(
                              [
                                {
                                  id: `${currentCase.id}::${variant.id}`,
                                  experimentId: experiment.id,
                                  caseId: currentCase.id,
                                  caseName: currentCase.name,
                                  leftVariantId: baselineVariant?.id,
                                  rightVariantId: variant.id,
                                  positionPeers: positionPeers(currentCase, visibleVariants, row, variant.id, resolved),
                                  left: { label: baselineVariant?.name || "基准", path: basePath,
                                    prompt: currentCase.template.prompt, negative: currentCase.template.negative },
                                  right: {
                                    label: variant.name,
                                    path: cell.resultImage!.path,
                                    prompt: resolved.effectivePrompt,
                                    negative: resolved.effectiveNegative,
                                    params: resolved.effectiveParams,
                                    vibe: resolved.effectiveVibe,
                                    actualDiff: resolved.actualDiff,
                                  },
                                  rating: cell.rating,
                                  note: cell.note,
                                  similarity: cell.similarity,
                                },
                              ],
                              0,
                            )
                          }
                          type="button"
                        >
                          <Columns size={11} /> 深度对比
                        </button>
                      ) : null}
                      <button
                        className="cv2-overlay-btn"
                        disabled={isRunning}
                        onClick={() =>
                          onRunCells([{ caseId: currentCase.id, variantId: variant.id }], false)
                        }
                        type="button"
                      >
                        <Play size={11} /> 重跑
                      </button>
                    </div>
                  </>
                ) : (
                  <div className="cv2-cell-placeholder">
                    <button
                      className="cv2-btn secondary compact"
                      disabled={isRunning || resolved.isNoOp || Boolean(resolved.actualDiff.positionIssue)}
                      onClick={() =>
                        onRunCells([{ caseId: currentCase.id, variantId: variant.id }], false)
                      }
                      type="button"
                    >
                      <Play size={11} /> {resolved.actualDiff.positionIssue ? "配方待确认" : resolved.isNoOp ? "无实际差异" : "生成"}
                    </button>
                  </div>
                )}
              </div>

              <div className="cv2-badges-wrap">
                {badges.map((badge, i) => <ActualDiffBadge badge={badge} key={i} />)}
              </div>
            </div>
          );
        })}
      </div>
    </div>
  );
}
