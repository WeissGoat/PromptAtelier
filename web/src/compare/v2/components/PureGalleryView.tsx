import { Check, Columns, Loader2, Star, X as XIcon } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { imageUrl, thumbUrl } from "../../../api/client";
import type { ImageDetailItem, ImageDetailSeries } from "../../../components/ImageDetailDialog";
import {
  formatActualDiffLabel,
  formatSimilarityPercent,
  getCaseDuplicateMap,
  pickPrimarySimilarity,
} from "../diffEngine";
import { positionPeers } from "../pairPositions";
import type {
  CellRating,
  CellResult,
  CompareExperiment,
  ExperimentPageRequest,
  ComparePairItem,
  OpenCompareDetailPayload,
  SourceCase,
  VariantSpec,
} from "../types";

type WidthMode = "fit" | "520" | "720" | "960";
type QualityMode = "original" | "hd";

type PureGalleryColumn =
  | {
      key: "__source__";
      kind: "source";
      label: string;
      avgSimText: string | null;
    }
  | {
      key: string;
      kind: "variant";
      label: string;
      variant: VariantSpec;
      isBaseline: boolean;
      avgSimText: string | null;
    };

type PureGalleryViewProps = {
  experiment: CompareExperiment;
  hasActiveChildModal: boolean;
  initialCaseId?: string;
  initialVariantId?: string;
  onPage?: (page: ExperimentPageRequest) => void;
  onClose: () => void;
  onRateCell: (caseId: string, variantId: string, rating: CellRating | null) => void;
  onToggleVariantVisible: (variantId: string, visible: boolean) => void;
  onOpenDeepCompare: (items: ComparePairItem[], startIndex: number) => void;
  onOpenImageDetail: (payload: OpenCompareDetailPayload) => void;
};

const COL_GAP = 6;
const ROW_GAP = 8;
const H_PAD = 12;
const OVERSCAN_ROWS = 3;

export function PureGalleryView({
  experiment,
  hasActiveChildModal,
  initialCaseId,
  initialVariantId,
  onClose,
  onPage,
  onRateCell,
  onToggleVariantVisible,
  onOpenDeepCompare,
  onOpenImageDetail,
}: PureGalleryViewProps) {
  const cases = experiment.cases;
  const page = experiment.page;
  const targetRow = useRef<number | null>(null);
  const hasAnySource = useMemo(
    () => cases.some((c) => Boolean(c.template.sourceImage?.sourcePath)),
    [cases],
  );
  const [showSource, setShowSource] = useState(hasAnySource);
  const [quality, setQuality] = useState<QualityMode>("original");
  const [widthMode, setWidthMode] = useState<WidthMode>("fit");
  const [jumpDraft, setJumpDraft] = useState("");
  const [scrollTop, setScrollTop] = useState(0);
  const [viewportHeight, setViewportHeight] = useState(
    () => (typeof window !== "undefined" && window.innerHeight > 38 ? window.innerHeight - 38 : 900),
  );
  const [containerWidth, setContainerWidth] = useState(
    () => (typeof window !== "undefined" && window.innerWidth > 0 ? window.innerWidth : 1440),
  );
  const [highlightTarget, setHighlightTarget] = useState<{ caseId: string; variantId?: string } | null>(
    () => (initialCaseId ? { caseId: initialCaseId, variantId: initialVariantId } : null),
  );
  const pendingInitialRef = useRef(Boolean(initialCaseId));
  const scrollRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    const el = scrollRef.current;
    if (!el) return;

    function measure() {
      if (!el) return;
      if (el.clientWidth > 0) setContainerWidth(el.clientWidth);
      if (el.clientHeight > 0) setViewportHeight(el.clientHeight);
    }

    measure();
    if (typeof ResizeObserver === "undefined") return;
    const ro = new ResizeObserver(measure);
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  const visibleVariants = useMemo(
    () => experiment.variants.filter((v) => v.visible !== false),
    [experiment.variants],
  );

  const baselineVariant = useMemo(
    () => experiment.variants.find((v) => v.role === "baseline") ?? experiment.variants[0] ?? null,
    [experiment.variants],
  );

  const avgSimByVariant = useMemo(() => {
    const buckets = new Map<string, { base: number[]; src: number[] }>();
    for (const v of experiment.variants) {
      buckets.set(v.id, { base: [], src: [] });
    }
    for (const sc of cases) {
      const row = experiment.cells[sc.id] ?? {};
      for (const v of experiment.variants) {
        const cell = row[v.id];
        const b = buckets.get(v.id)!;
        if (typeof cell?.similarity?.vsBaseline?.similarity === "number") {
          b.base.push(cell.similarity.vsBaseline.similarity);
        }
        if (typeof cell?.similarity?.vsSource?.similarity === "number") {
          b.src.push(cell.similarity.vsSource.similarity);
        }
      }
    }
    const result = new Map<string, string | null>();
    for (const v of experiment.variants) {
      const b = buckets.get(v.id)!;
      if (v.role !== "baseline" && b.base.length > 0) {
        const avg = b.base.reduce((s, x) => s + x, 0) / b.base.length;
        result.set(v.id, `${(avg * 100).toFixed(1)}%`);
      } else if (b.src.length > 0) {
        const avg = b.src.reduce((s, x) => s + x, 0) / b.src.length;
        result.set(v.id, `${(avg * 100).toFixed(1)}%`);
      } else {
        result.set(v.id, null);
      }
    }
    return result;
  }, [cases, experiment.cells, experiment.variants]);

  const columns = useMemo<PureGalleryColumn[]>(() => {
    const cols: PureGalleryColumn[] = [];
    if (hasAnySource && showSource) {
      cols.push({
        key: "__source__",
        kind: "source",
        label: "底图原图",
        avgSimText: null,
      });
    }
    for (const v of visibleVariants) {
      cols.push({
        key: v.id,
        kind: "variant",
        label: v.name,
        variant: v,
        isBaseline: v.role === "baseline",
        avgSimText: avgSimByVariant.get(v.id) ?? null,
      });
    }
    return cols;
  }, [avgSimByVariant, hasAnySource, showSource, visibleVariants]);

  const colCount = Math.max(1, columns.length);
  const colWidth = useMemo(() => {
    if (widthMode !== "fit") return Number(widthMode);
    const available = containerWidth - H_PAD * 2 - (colCount - 1) * COL_GAP;
    return Math.max(360, Math.floor(available / colCount));
  }, [colCount, containerWidth, widthMode]);

  const gridWidth = colCount * colWidth + (colCount - 1) * COL_GAP;

  const { rowHeights, rowOffsets, totalHeight } = useMemo(() => {
    const heights: number[] = [];
    const offsets: number[] = [];
    let y = 0;
    for (const sc of cases) {
      const w = Math.max(1, sc.template.width || 1024);
      const h = Math.max(1, sc.template.height || 1024);
      const aspect = Math.min(2.5, Math.max(0.35, h / w));
      const rh = Math.max(180, Math.round(colWidth * aspect));
      heights.push(rh);
      offsets.push(y);
      y += rh + ROW_GAP;
    }
    return {
      rowHeights: heights,
      rowOffsets: offsets,
      totalHeight: Math.max(0, y - ROW_GAP),
    };
  }, [cases, colWidth]);

  const { firstVisibleIdx, startIdx, endIdx } = useMemo(() => {
    if (cases.length === 0) {
      return { firstVisibleIdx: 0, startIdx: 0, endIdx: -1 };
    }
    let first = 0;
    while (first < cases.length - 1 && rowOffsets[first] + rowHeights[first] < scrollTop) {
      first += 1;
    }
    const bottomEdge = scrollTop + viewportHeight;
    let last = first;
    while (last < cases.length - 1 && rowOffsets[last + 1] <= bottomEdge) {
      last += 1;
    }
    return {
      firstVisibleIdx: first,
      startIdx: Math.max(0, first - OVERSCAN_ROWS),
      endIdx: Math.min(cases.length - 1, last + OVERSCAN_ROWS),
    };
  }, [cases.length, rowHeights, rowOffsets, scrollTop, viewportHeight]);

  const topSpacer = startIdx > 0 ? rowOffsets[startIdx] : 0;
  const bottomSpacer =
    endIdx >= startIdx && endIdx < cases.length - 1
      ? Math.max(0, totalHeight - (rowOffsets[endIdx] + rowHeights[endIdx] + ROW_GAP))
      : 0;

  const scrollToRow = useCallback(
    (index: number) => {
      if (cases.length === 0) return;
      const clamped = Math.max(0, Math.min(cases.length - 1, index));
      const targetY = rowOffsets[clamped] ?? 0;
      const el = scrollRef.current;
      if (el) {
        if (typeof el.scrollTo === "function") {
          el.scrollTo({ top: targetY, behavior: "smooth" });
        } else {
          el.scrollTop = targetY;
        }
      }
      setScrollTop(targetY);
    },
    [cases.length, rowOffsets],
  );

  useEffect(() => {
    if (!initialCaseId) return;
    setHighlightTarget({ caseId: initialCaseId, variantId: initialVariantId });
    const timer = window.setTimeout(() => setHighlightTarget(null), 2400);
    return () => window.clearTimeout(timer);
  }, [initialCaseId, initialVariantId]);

  useEffect(() => {
    if (!pendingInitialRef.current || !initialCaseId) return;
    const rowIdx = cases.findIndex((c) => c.id === initialCaseId);
    if (rowIdx < 0) {
      pendingInitialRef.current = false;
      return;
    }
    const targetY = rowOffsets[rowIdx] ?? 0;
    setScrollTop(targetY);
    const el = scrollRef.current;
    if (el) {
      el.scrollTop = targetY;
      if (initialVariantId) {
        const colIdx = columns.findIndex((col) => col.key === initialVariantId);
        if (colIdx >= 0) {
          const colLeft = colIdx * (colWidth + COL_GAP);
          const targetX = Math.max(
            0,
            colLeft - Math.max(0, Math.floor((containerWidth - colWidth) / 2)),
          );
          el.scrollLeft = targetX;
        }
      }
    }
    const timer = window.setTimeout(() => {
      pendingInitialRef.current = false;
    }, 150);
    return () => window.clearTimeout(timer);
  }, [cases, colWidth, columns, containerWidth, initialCaseId, initialVariantId, rowOffsets]);

  useEffect(() => {
    if (!page || targetRow.current === null) return;
    const index = targetRow.current - page.offset;
    if (index >= 0 && index < cases.length) {
      targetRow.current = null;
      scrollToRow(index);
    }
  }, [page, cases.length, scrollToRow]);

  function jumpTo(index: number) {
    if (!page || !onPage) return scrollToRow(index);
    const row = Math.max(0, Math.min(index, page.total - 1));
    const offset = Math.floor(row / page.limit) * page.limit;
    if (offset === page.offset) return scrollToRow(row - offset);
    pendingInitialRef.current = false;
    targetRow.current = row;
    onPage({ query: page.query, limit: page.limit, offset });
  }

  useEffect(() => {
    function onKeyDown(e: KeyboardEvent) {
      if (hasActiveChildModal) return;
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
      if (e.key === "Escape") {
        e.preventDefault();
        onClose();
        return;
      }
      if (e.key === "j" || e.key === "J") {
        e.preventDefault();
        scrollToRow(firstVisibleIdx + 1);
      } else if (e.key === "k" || e.key === "K") {
        e.preventDefault();
        scrollToRow(firstVisibleIdx - 1);
      }
    }
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [firstVisibleIdx, hasActiveChildModal, onClose, scrollToRow]);

  const resolveImgSrc = useCallback(
    (path: string) => (quality === "original" ? imageUrl(path) : thumbUrl(path, 1280)),
    [quality],
  );

  const rowDetailSeries = useMemo<ImageDetailSeries[]>(() => {
    return cases
      .map((sc) => {
        const row = experiment.cells[sc.id] ?? {};
        const dupMap = getCaseDuplicateMap(sc, experiment.variants, row);
        const sp = sc.template.sourceImage?.sourcePath;
        const hasBaseResult = Boolean(baselineVariant && row[baselineVariant.id]?.resultImage?.path);
        const items: ImageDetailItem[] = [];
        if (showSource && sp) {
          items.push({
            path: sp,
            columnKey: "__source__",
            label: "底图原图",
            name: `${sc.name} · 底图原图`,
            badge: `原图 · #${sc.template.seed}`,
            isControlGroup: !hasBaseResult,
          });
        }
        for (const v of visibleVariants) {
          const p = row[v.id]?.resultImage?.path;
          if (!p) continue;
          const isBase = v.role === "baseline";
          const resolved = dupMap.get(v.id)?.resolved;
          items.push({
            path: p,
            columnKey: v.id,
            label: v.name,
            name: `${sc.name} · ${v.name}`,
            badge: isBase
              ? "对照组 (基准)"
              : resolved
              ? formatActualDiffLabel(resolved.actualDiff, false)
              : undefined,
            isControlGroup: isBase,
          });
        }
        return { id: sc.id, title: sc.name, items };
      })
      .filter((s) => s.items.length > 0);
  }, [baselineVariant, cases, experiment.cells, experiment.variants, showSource, visibleVariants]);

  function openRowDetail(caseId: string, targetPath: string) {
    const sIdx = rowDetailSeries.findIndex((s) => s.id === caseId);
    if (sIdx < 0) return;
    const colIdx = rowDetailSeries[sIdx].items.findIndex((it) => it.path === targetPath);
    onOpenImageDetail({
      series: rowDetailSeries,
      seriesIndex: sIdx,
      index: Math.max(0, colIdx),
    });
  }

  function openCompareForCell(sourceCase: SourceCase, variant: VariantSpec, cell: CellResult) {
    if (!cell.resultImage?.path) return;
    const pairs: ComparePairItem[] = [];
    let targetIdx = 0;

    for (const sc of cases) {
      const row = experiment.cells[sc.id] ?? {};
      const rCell = row[variant.id];
      if (!rCell?.resultImage?.path) continue;
      const baseCell = baselineVariant ? row[baselineVariant.id] : undefined;
      const useSourceAsLeft = variant.role === "baseline" || !baseCell?.resultImage?.path;
      const leftPath = useSourceAsLeft
        ? sc.template.sourceImage?.sourcePath
        : baseCell?.resultImage?.path;
      if (!leftPath) continue;

      const resolvedRight = getCaseDuplicateMap(sc, [variant], row).get(variant.id)?.resolved;
      const resolvedLeft =
        !useSourceAsLeft && baselineVariant
          ? getCaseDuplicateMap(sc, [baselineVariant], row).get(baselineVariant.id)?.resolved
          : undefined;

      if (sc.id === sourceCase.id) {
        targetIdx = pairs.length;
      }

      pairs.push({
        id: `${sc.id}::${variant.id}`,
        experimentId: experiment.id,
        caseId: sc.id,
        caseName: sc.name,
        positionPeers: positionPeers(sc, visibleVariants, row, variant.id, resolvedRight),
        leftVariantId: useSourceAsLeft ? undefined : baselineVariant?.id,
        rightVariantId: variant.id,
        left: {
          label: useSourceAsLeft ? "底图原图" : baselineVariant?.name || "对照组",
          path: leftPath,
          prompt: resolvedLeft?.effectivePrompt ?? sc.template.prompt,
          negative: resolvedLeft?.effectiveNegative ?? sc.template.negative,
          params: resolvedLeft?.effectiveParams,
          vibe: resolvedLeft?.effectiveVibe,
          actualDiff: resolvedLeft?.actualDiff,
        },
        right: {
          label: variant.name,
          path: rCell.resultImage.path,
          prompt: resolvedRight?.effectivePrompt,
          negative: resolvedRight?.effectiveNegative,
          params: resolvedRight?.effectiveParams,
          vibe: resolvedRight?.effectiveVibe,
          actualDiff: resolvedRight?.actualDiff,
        },
        rating: rCell.rating,
        note: rCell.note,
        similarity: rCell.similarity,
      });
    }

    if (pairs.length > 0) {
      onOpenDeepCompare(pairs, targetIdx);
    }
  }

  const gridTemplateColumns = `repeat(${colCount}, ${colWidth}px)`;
  const visibleSlice = endIdx >= startIdx ? cases.slice(startIdx, endIdx + 1) : [];

  return (
    <div
      aria-label="纯图大视图"
      className="cv2-pg-overlay"
      data-testid="cv2-pure-gallery"
      role="region"
    >
      <header className="cv2-pg-topbar">
        <div className="cv2-pg-top-group">
          <span className="cv2-pg-title" title={experiment.name}>
            {experiment.name}
          </span>
          <span className="cv2-pg-progress">
            第 {cases.length > 0 ? (page?.offset ?? 0) + firstVisibleIdx + 1 : 0} / {page?.total ?? cases.length} 组
          </span>
          {page && onPage && <>
            <button className="cv2-pg-pill" type="button" disabled={!page.offset}
              onClick={() => jumpTo(page.offset - page.limit)}>上一页</button>
            <button className="cv2-pg-pill" type="button" disabled={page.offset + page.limit >= page.total}
              onClick={() => jumpTo(page.offset + page.limit)}>下一页</button>
          </>}
          <form
            className="cv2-pg-jump-form"
            onSubmit={(e) => {
              e.preventDefault();
              const num = Number.parseInt(jumpDraft, 10);
              if (Number.isFinite(num) && num >= 1) {
                jumpTo(num - 1);
                setJumpDraft("");
              }
            }}
          >
            <input
              aria-label="跳转到第几组"
              className="cv2-pg-jump-input"
              onChange={(e) => setJumpDraft(e.target.value)}
              placeholder="跳行"
              type="text"
              value={jumpDraft}
            />
          </form>
        </div>

        <div className="cv2-pg-top-group cv2-pg-col-pills">
          {hasAnySource ? (
            <button
              className={`cv2-pg-pill ${showSource ? "active" : ""}`}
              onClick={() => setShowSource((v) => !v)}
              type="button"
            >
              底图原图
            </button>
          ) : null}
          {experiment.variants.map((v) => (
            <button
              className={`cv2-pg-pill ${v.visible !== false ? "active" : ""}`}
              key={v.id}
              onClick={() => onToggleVariantVisible(v.id, v.visible === false)}
              type="button"
            >
              {v.name}
            </button>
          ))}
        </div>

        <div className="cv2-pg-top-group">
          <div className="cv2-pg-segmented" role="group" aria-label="列宽">
            {(
              [
                ["fit", "铺满"],
                ["520", "520"],
                ["720", "720"],
                ["960", "960"],
              ] as const
            ).map(([modeKey, label]) => (
              <button
                className={widthMode === modeKey ? "active" : ""}
                key={modeKey}
                onClick={() => setWidthMode(modeKey)}
                type="button"
              >
                {label}
              </button>
            ))}
          </div>

          <div className="cv2-pg-segmented" role="group" aria-label="画质">
            <button
              className={quality === "original" ? "active" : ""}
              onClick={() => setQuality("original")}
              type="button"
            >
              原图
            </button>
            <button
              className={quality === "hd" ? "active" : ""}
              onClick={() => setQuality("hd")}
              type="button"
            >
              高清 1280
            </button>
          </div>

          <button className="cv2-pg-close-btn" onClick={onClose} type="button">
            <XIcon size={14} /> 退出 (Esc)
          </button>
        </div>
      </header>

      <div
        className="cv2-pg-scroll"
        onPointerDown={() => {
          pendingInitialRef.current = false;
        }}
        onScroll={(e) => setScrollTop(e.currentTarget.scrollTop)}
        onWheel={() => {
          pendingInitialRef.current = false;
        }}
        ref={scrollRef}
      >
        <div
          className="cv2-pg-canvas"
          style={{ minWidth: gridWidth + H_PAD * 2, padding: `0 ${H_PAD}px ${ROW_GAP}px` }}
        >
          <div
            className="cv2-pg-col-header"
            style={{ width: gridWidth, gridTemplateColumns, columnGap: COL_GAP }}
          >
            {columns.map((col) => (
              <div className="cv2-pg-col-head-cell" key={col.key} title={col.label}>
                <span className="cv2-pg-col-name">{col.label}</span>
                {col.avgSimText ? (
                  <span className="cv2-pg-col-sim">· {col.avgSimText}</span>
                ) : null}
              </div>
            ))}
          </div>

          {topSpacer > 0 ? <div style={{ height: topSpacer }} /> : null}

          <div className="cv2-pg-rows" style={{ width: gridWidth, gap: ROW_GAP }}>
            {visibleSlice.map((sc, sliceOffset) => {
              const rowIdx = startIdx + sliceOffset;
              const rh = rowHeights[rowIdx] ?? 320;
              const row = experiment.cells[sc.id] ?? {};
              const dupMap = getCaseDuplicateMap(sc, experiment.variants, row);
              const sourcePath = sc.template.sourceImage?.sourcePath;

              const isRowHighlighted =
                Boolean(highlightTarget && highlightTarget.caseId === sc.id && !highlightTarget.variantId);

              return (
                <div
                  className={`cv2-pg-row${isRowHighlighted ? " highlighted" : ""}`}
                  data-case-id={sc.id}
                  key={sc.id}
                  style={{ height: rh, gridTemplateColumns, columnGap: COL_GAP }}
                >
                  {columns.map((col) => {
                    if (col.kind === "source") {
                      return (
                        <div className="cv2-pg-cell" key={col.key}>
                          {sourcePath ? (
                            <>
                              <img
                                alt={`${sc.name} - 底图原图`}
                                decoding="async"
                                onClick={() => openRowDetail(sc.id, sourcePath)}
                                src={resolveImgSrc(sourcePath)}
                              />
                              <div className="cv2-pg-hover-bar">
                                <span className="cv2-pg-hover-label">
                                  #{rowIdx + 1} · {sc.name}
                                </span>
                              </div>
                            </>
                          ) : (
                            <div className="cv2-pg-placeholder">无原图</div>
                          )}
                        </div>
                      );
                    }

                    const variant = col.variant;
                    const cell: CellResult = row[variant.id] ?? { status: "idle" };
                    const info = dupMap.get(variant.id);
                    const isNoOp = Boolean(info?.resolved.isNoOp);
                    const isDup = Boolean(info?.isDuplicate);
                    const primarySim = pickPrimarySimilarity(cell.similarity, col.isBaseline);
                    const simPct = formatSimilarityPercent(primarySim?.score);

                    const isCellHighlighted = Boolean(
                      highlightTarget &&
                        highlightTarget.caseId === sc.id &&
                        highlightTarget.variantId === col.key,
                    );

                    return (
                      <div
                        className={`cv2-pg-cell${isCellHighlighted ? " highlighted" : ""}`}
                        data-variant-id={variant.id}
                        key={col.key}
                      >
                        {cell.resultImage?.path ? (
                          <>
                            <img
                              alt={`${sc.name} - ${variant.name}`}
                              decoding="async"
                              onClick={() => openRowDetail(sc.id, cell.resultImage!.path)}
                              src={resolveImgSrc(cell.resultImage.path)}
                            />
                            {cell.rating ? (
                              <span
                                className={`cv2-pg-rating-mark ${cell.rating}`}
                                aria-label={`评分: ${cell.rating}`}
                              >
                                {cell.rating === "star" ? (
                                  <Star size={12} />
                                ) : cell.rating === "pass" ? (
                                  <Check size={12} />
                                ) : (
                                  <XIcon size={12} />
                                )}
                              </span>
                            ) : null}
                            <div className="cv2-pg-hover-bar">
                              <span className="cv2-pg-hover-label">
                                #{rowIdx + 1}
                                {simPct ? ` · ${primarySim?.label} ${simPct}` : ""}
                              </span>
                              <div className="cv2-pg-hover-actions">
                                {(
                                  [
                                    ["star", Star, "推荐"],
                                    ["pass", Check, "可用"],
                                    ["fail", XIcon, "翻车"],
                                  ] as const
                                ).map(([rKey, IconComp, title]) => (
                                  <button
                                    className={`cv2-pg-action-btn ${
                                      cell.rating === rKey ? `active ${rKey}` : ""
                                    }`}
                                    key={rKey}
                                    onClick={(e) => {
                                      e.stopPropagation();
                                      onRateCell(
                                        sc.id,
                                        variant.id,
                                        cell.rating === rKey ? null : rKey,
                                      );
                                    }}
                                    title={title}
                                    type="button"
                                  >
                                    <IconComp size={12} />
                                  </button>
                                ))}
                                {(sourcePath || !col.isBaseline) ? (
                                  <button
                                    className="cv2-pg-action-btn"
                                    onClick={(e) => {
                                      e.stopPropagation();
                                      openCompareForCell(sc, variant, cell);
                                    }}
                                    title="分屏/闪烁深度对比"
                                    type="button"
                                  >
                                    <Columns size={12} /> 对比
                                  </button>
                                ) : null}
                              </div>
                            </div>
                          </>
                        ) : (
                          <div className="cv2-pg-placeholder">
                            {cell.status === "running" || cell.status === "queued" ? (
                              <>
                                <Loader2 className="spinning" size={18} />
                                <span>{cell.status === "running" ? "生成中" : "排队中"}</span>
                              </>
                            ) : info?.resolved.actualDiff.positionIssue ? (
                              <span title={info.resolved.actualDiff.positionIssue}>配方待确认</span>
                            ) : cell.status === "failed" ? (
                              <span>失败</span>
                            ) : isNoOp || isDup ? (
                              <span>跳过</span>
                            ) : (
                              <span>未生成</span>
                            )}
                          </div>
                        )}
                      </div>
                    );
                  })}
                </div>
              );
            })}
          </div>

          {bottomSpacer > 0 ? <div style={{ height: bottomSpacer }} /> : null}
        </div>
      </div>
    </div>
  );
}
